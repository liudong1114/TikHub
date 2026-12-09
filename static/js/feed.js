// Single-card TikTok-style Discovery Feed controller

import { api } from "./api.js";
import { formatCount, renderSurgeChart } from "./chart.js";
import { copyAiInstallPrompt } from "./prompt.js";

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export class FeedController {
  constructor(opts) {
    this.stageEl = document.getElementById("card-stage");
    this.viewportEl = document.getElementById("card-viewport");
    this.feedViewEl = document.getElementById("view-feed");
    this.prevBtn = document.getElementById("btn-prev-card");
    this.nextBtn = document.getElementById("btn-next-card");
    this.progressEl = document.getElementById("feed-progress-indicator");

    this.onToast = opts.onToast;
    this.onCountsChanged = opts.onCountsChanged;
    this.onOpenSettings = opts.onOpenSettings;
    this.onTriggerRefresh = opts.onTriggerRefresh;
    this.onOpenLightbox = opts.onOpenLightbox;
    this.onOpenTranslation = opts.onOpenTranslation;
    this.onSavedStateChanged = opts.onSavedStateChanged;

    this.items = [];
    this.currentIndex = -1;
    this.mediaIndex = 0;
    this.loading = false;
    this.poolExhausted = false;
    this.totalActive = 0;
    this.activeChannel = "all";
    this._channelStates = {};
    this._seenIds = new Set();
    this._impressedIds = new Set();
    this._loadToken = 0;
    this._prefetchingFeed = false;
    this.autoTranslate = true;
    this.hasLlmKey = false;
    this._prefetchingIds = new Set();
    this._autoDigestingIds = new Set();

    // Dwell tracking (pauses when tab hidden)
    this.activeRepoId = null;
    this.dwellAccumMs = 0;
    this.dwellResumeTs = 0;

    // Wheel gesture state machine & live drag state
    this.lastWheelNavTs = 0;
    this.wheelDeltaAccum = 0;
    this.wheelResetTimer = null;
    this.wheelGestureLocked = false;
    this.wheelGestureUnlockTimer = null;
    this.wheelGestureDir = 0;
    this.wheelLastAbsDelta = 0;
    this.wheelMinAbsSinceLock = Infinity;
    this.touchStartY = null;
    this.touchStartX = null;
    this.touchCurrentDy = 0;

    this._bindEvents();
  }

  _activeCardEl() {
    return this.stageEl.querySelector(".repo-card:not(.exit-ghost)");
  }

  _clearWheelNudge() {
    this.wheelDeltaAccum = 0;
    const card = this._activeCardEl();
    if (card) {
      card.classList.remove("is-dragging");
      card.style.transform = "";
    }
  }

  _bounce(edge) {
    const card = this._activeCardEl();
    if (!card) return;
    card.classList.remove("bounce-top", "bounce-bottom", "enter-next", "enter-prev");
    void card.offsetWidth; // trigger reflow so repeated boundary hits animate
    card.classList.add(edge === "top" ? "bounce-top" : "bounce-bottom");
  }

  _bindEvents() {
    this.prevBtn.addEventListener("click", () => this.prev());
    this.nextBtn.addEventListener("click", () => this.next());

    const channelBar = document.getElementById("channel-bar");
    if (channelBar) {
      channelBar.querySelectorAll(".channel-pill").forEach((pill) => {
        pill.addEventListener("click", () => {
          const ch = pill.dataset.channel || "all";
          this.setChannel(ch);
        });
      });
    }

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (window.innerWidth >= 960 && this.currentItem()) {
          this._prefetchUpcomingTranslations();
        }
      }, 240);
    });

    // Pause/resume dwell timer accurately on tab visibility change
    document.addEventListener("visibilitychange", () => {
      if (!this.activeRepoId) return;
      if (document.hidden) {
        this._pauseDwell();
      } else {
        this._resumeDwell();
      }
    });

    // Listen on the entire feed view with momentum-aware gesture lock (prevents macOS double-swipe)
    this.feedViewEl.addEventListener(
      "wheel",
      (e) => {
        if (!this.feedViewEl.classList.contains("active")) return;
        const searchPanel = document.getElementById("search-results-panel");
        if (searchPanel && !searchPanel.classList.contains("hidden")) return;
        const settingsModal = document.getElementById("settings-modal");
        const translateModal = document.getElementById("translate-modal");
        const lightboxModal = document.getElementById("lightbox-modal");
        if (
          (settingsModal && !settingsModal.classList.contains("hidden")) ||
          (translateModal && !translateModal.classList.contains("hidden")) ||
          (lightboxModal && !lightboxModal.classList.contains("hidden"))
        ) {
          return;
        }
        if (Math.abs(e.deltaY) < Math.abs(e.deltaX)) return;

        // Allow natural scrolling inside the widescreen inline README digest box
        const digestBox = e.target && e.target.closest ? e.target.closest(".inline-digest-box") : null;
        if (digestBox && digestBox.scrollHeight > digestBox.clientHeight + 2) {
          const atTop = digestBox.scrollTop <= 0 && e.deltaY < 0;
          const atBottom = digestBox.scrollTop + digestBox.clientHeight >= digestBox.scrollHeight - 1 && e.deltaY > 0;
          if (!atTop && !atBottom) {
            return;
          }
        }
        e.preventDefault();

        const absY = Math.abs(e.deltaY);
        if (absY < 1) return;
        const signY = e.deltaY > 0 ? 1 : -1;
        const now = Date.now();

        if (this.wheelGestureLocked) {
          // Keep extending unlock timer until wheel inertia completely stops (150ms silence)
          clearTimeout(this.wheelGestureUnlockTimer);
          this.wheelGestureUnlockTimer = setTimeout(() => {
            this.wheelGestureLocked = false;
            this.wheelDeltaAccum = 0;
            this.wheelMinAbsSinceLock = Infinity;
          }, 150);

          if (absY < this.wheelMinAbsSinceLock) {
            this.wheelMinAbsSinceLock = absY;
          }

          const elapsed = now - this.lastWheelNavTs;
          const reversed = elapsed >= 220 && signY !== this.wheelGestureDir && absY >= 12;
          const reaccelerated =
            elapsed >= 320 &&
            absY >= 24 &&
            absY > Math.max(this.wheelMinAbsSinceLock, this.wheelLastAbsDelta) * 2.1;

          this.wheelLastAbsDelta = absY;
          if (!reversed && !reaccelerated) {
            return;
          }

          // User explicitly reversed or flicked again sharply: unlock for this new gesture
          clearTimeout(this.wheelGestureUnlockTimer);
          this.wheelGestureLocked = false;
          this.wheelDeltaAccum = 0;
          this.wheelMinAbsSinceLock = Infinity;
        }

        if (this.wheelDeltaAccum !== 0 && Math.sign(this.wheelDeltaAccum) !== signY) {
          this.wheelDeltaAccum = 0;
        }
        this.wheelDeltaAccum += e.deltaY;

        // Subtle live micro-follow before threshold is crossed
        const card = this._activeCardEl();
        if (card) {
          const nudge = Math.max(-22, Math.min(22, -this.wheelDeltaAccum * 0.45));
          card.classList.add("is-dragging");
          card.style.transform = `translateY(${nudge.toFixed(1)}px)`;
        }
        clearTimeout(this.wheelResetTimer);
        this.wheelResetTimer = setTimeout(() => this._clearWheelNudge(), 140);

        if (Math.abs(this.wheelDeltaAccum) >= 38) {
          const dir = this.wheelDeltaAccum > 0 ? 1 : -1;
          clearTimeout(this.wheelResetTimer);
          this._clearWheelNudge();

          this.wheelGestureLocked = true;
          this.wheelGestureDir = dir;
          this.lastWheelNavTs = now;
          this.wheelLastAbsDelta = absY;
          this.wheelMinAbsSinceLock = absY;
          clearTimeout(this.wheelGestureUnlockTimer);
          this.wheelGestureUnlockTimer = setTimeout(() => {
            this.wheelGestureLocked = false;
            this.wheelDeltaAccum = 0;
            this.wheelMinAbsSinceLock = Infinity;
          }, 150);

          if (dir > 0) this.next();
          else this.prev();
        }
      },
      { passive: false }
    );

    // Live vertical touch drag + snap for trackpad/touchscreen
    this.viewportEl.addEventListener(
      "touchstart",
      (e) => {
        if (e.touches.length !== 1) return;
        this.touchStartY = e.touches[0].clientY;
        this.touchStartX = e.touches[0].clientX;
        this.touchCurrentDy = 0;
        const card = this._activeCardEl();
        if (card) card.classList.add("is-dragging");
      },
      { passive: true }
    );

    this.viewportEl.addEventListener(
      "touchmove",
      (e) => {
        if (this.touchStartY === null || e.touches.length !== 1) return;
        const dy = this.touchStartY - e.touches[0].clientY;
        const dx = Math.abs(this.touchStartX - e.touches[0].clientX);
        if (Math.abs(dy) > dx) {
          this.touchCurrentDy = dy;
          const card = this._activeCardEl();
          if (card) {
            const offset = Math.max(-130, Math.min(130, -dy * 0.55));
            card.style.transform = `translateY(${offset.toFixed(1)}px)`;
          }
        }
      },
      { passive: true }
    );

    this.viewportEl.addEventListener(
      "touchend",
      () => {
        if (this.touchStartY === null) return;
        const dy = this.touchCurrentDy;
        this.touchStartY = null;
        this.touchStartX = null;
        this.touchCurrentDy = 0;

        const card = this._activeCardEl();
        if (card) {
          card.classList.remove("is-dragging");
          card.style.transform = "";
        }
        if (Math.abs(dy) > 48) {
          if (dy > 0) this.next();
          else this.prev();
        }
      },
      { passive: true }
    );
  }

  handleKeydown(e) {
    if (e.key === "ArrowDown" || e.key === "j" || e.key === "J") {
      e.preventDefault();
      this.next();
    } else if (e.key === "ArrowUp" || e.key === "k" || e.key === "K") {
      e.preventDefault();
      this.prev();
    } else if (e.key === "s" || e.key === "S") {
      e.preventDefault();
      this.toggleSaveCurrent();
    } else if (e.key === "x" || e.key === "X") {
      e.preventDefault();
      this.dismissCurrent();
    } else if (e.key === "o" || e.key === "O") {
      e.preventDefault();
      this.openCurrentRepo();
    } else if (e.key === "t" || e.key === "T") {
      e.preventDefault();
      this.translateCurrent();
    }
  }

  setTranslateConfig({ hasLlmKey, autoTranslate }) {
    if (typeof hasLlmKey === "boolean") this.hasLlmKey = hasLlmKey;
    if (typeof autoTranslate === "boolean") this.autoTranslate = autoTranslate;
    if (this.hasLlmKey && this.autoTranslate && this.currentItem()) {
      this._prefetchUpcomingTranslations();
    }
  }

  _saveCurrentChannelState() {
    if (this.items.length > 0 && this.currentIndex >= 0) {
      this._channelStates[this.activeChannel] = {
        items: this.items,
        currentIndex: this.currentIndex,
        mediaIndex: this.mediaIndex,
        poolExhausted: this.poolExhausted,
        totalActive: this.totalActive,
      };
    } else {
      delete this._channelStates[this.activeChannel];
    }
  }

  _forEachOtherChannelState(fn) {
    for (const [ch, state] of Object.entries(this._channelStates)) {
      if (ch === this.activeChannel || !state || !Array.isArray(state.items)) continue;
      fn(ch, state);
    }
  }

  _syncSavedState(repoId, isSaved) {
    const idx = this.items.findIndex((r) => r.id === repoId);
    if (idx >= 0) {
      this.items[idx] = { ...this.items[idx], is_saved: isSaved };
    }
    this._forEachOtherChannelState((_, state) => {
      const otherIdx = state.items.findIndex((r) => r.id === repoId);
      if (otherIdx >= 0) {
        state.items[otherIdx] = { ...state.items[otherIdx], is_saved: isSaved };
      }
    });
  }

  clearAllChannelCaches() {
    this._channelStates = {};
  }

  async reloadAll(clearSeenMemory = false) {
    this.clearAllChannelCaches();
    if (clearSeenMemory) {
      this._seenIds.clear();
      this._impressedIds.clear();
    }
    await this.loadInitial(true);
  }

  async setChannel(channel) {
    const nextCh = channel || "all";
    if (nextCh === this.activeChannel && this.items.length > 0) return;

    this.flushCurrentDwell();
    this._saveCurrentChannelState();

    this.activeChannel = nextCh;
    const bar = document.getElementById("channel-bar");
    if (bar) {
      bar.querySelectorAll(".channel-pill").forEach((p) => {
        p.classList.toggle("active", (p.dataset.channel || "all") === nextCh);
      });
    }

    const cached = this._channelStates[nextCh];
    if (cached && Array.isArray(cached.items) && cached.items.length > 0) {
      this._loadToken += 1;
      this.loading = false;
      const curIdx = Math.max(0, Math.min(cached.currentIndex, cached.items.length - 1));
      const historyPart = cached.items.slice(0, curIdx + 1);
      const unseenUpcoming = cached.items.slice(curIdx + 1).filter((it) => !this._seenIds.has(it.id));
      this.items = [...historyPart, ...unseenUpcoming];
      this.currentIndex = curIdx;
      this.mediaIndex = cached.mediaIndex || 0;
      this.poolExhausted = Boolean(cached.poolExhausted);
      this.totalActive = Number(cached.totalActive || 0);
      this.render("none");
      this._prefetchIfNeeded();
      return;
    }

    await this.loadInitial(true);
  }

  _buildInlineDigestHtml(repo, isLoading = false) {
    const tx = repo.ai_readme_zh;
    if (tx && (tx.overview || (tx.features && tx.features.length) || tx.quickstart)) {
      const featsHtml = Array.isArray(tx.features) && tx.features.length
        ? `<ul class="inline-digest-list">${tx.features.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>`
        : "";
      const quickHtml = tx.quickstart
        ? `<pre class="translate-code">${escapeHtml(tx.quickstart)}</pre>`
        : "";
      return `
        <div class="inline-digest-head">
          <span>✦ DeepSeek 中文解读</span>
          <button class="btn btn-ghost" style="padding:2px 8px;font-size:11.5px;" id="inline-retranslate-btn">刷新解读</button>
        </div>
        ${tx.overview ? `<p class="inline-digest-overview">${escapeHtml(tx.overview)}</p>` : ""}
        ${featsHtml}
        ${quickHtml}
      `;
    }
    if (isLoading) {
      return `
        <div class="inline-digest-head"><span>✦ DeepSeek 中文解读</span></div>
        <p class="inline-digest-overview">正在静默阅读 README 并提炼中文解读…</p>
      `;
    }
    return `
      <div class="inline-digest-empty">
        <span>点击右侧或按 <kbd>T</kbd> 生成 README 完整中文解读</span>
        <button class="btn btn-tint" style="padding:4px 10px;font-size:12px;" id="inline-trigger-translate-btn">立即解读</button>
      </div>
    `;
  }

  _updateInlineDigestDOM(repo, isLoading = false) {
    const card = this._activeCardEl();
    if (!card) return;
    const box = card.querySelector(".inline-digest-box");
    if (!box) return;
    box.innerHTML = this._buildInlineDigestHtml(repo, isLoading);
    const triggerBtn = box.querySelector("#inline-trigger-translate-btn");
    if (triggerBtn) triggerBtn.addEventListener("click", () => this.translateCurrent(false));
    const reBtn = box.querySelector("#inline-retranslate-btn");
    if (reBtn) {
      reBtn.addEventListener("click", async () => {
        const targetId = repo.id;
        this._updateInlineDigestDOM(repo, true);
        try {
          const res = await api.translateRepo(targetId, true);
          if (res.repo) this.applyTranslatedRepo(res.repo);
        } catch (err) {
          this.onToast(err.message || "重新解读失败");
          if (this.currentItem() && this.currentItem().id === targetId) {
            this._updateInlineDigestDOM(this.currentItem(), false);
          }
        }
      });
    }
  }

  _prefetchUpcomingTranslations() {
    if (!this.autoTranslate || !this.hasLlmKey) return;

    // 1. Background-translate next 2-3 untranslated card summaries silently
    const upcoming = this.items.slice(this.currentIndex + 1, this.currentIndex + 4);
    for (const item of upcoming) {
      if (!item || item.ai_translated || item.is_demo || this._prefetchingIds.has(item.id)) continue;
      this._prefetchingIds.add(item.id);
      api
        .translateRepoSummary(item.id)
        .then((res) => {
          if (res && res.ok && res.repo) {
            this.applyTranslatedRepo(res.repo);
          }
        })
        .catch(() => {})
        .finally(() => {
          this._prefetchingIds.delete(item.id);
        });
    }

    // 2. In widescreen dual-pane mode, auto-load full Chinese README digest for the active card
    const cur = this.currentItem();
    if (
      cur &&
      window.innerWidth >= 960 &&
      !cur.ai_readme_zh &&
      !this._autoDigestingIds.has(cur.id)
    ) {
      const targetId = cur.id;
      this._autoDigestingIds.add(targetId);
      this._updateInlineDigestDOM(cur, true);
      api
        .translateRepo(targetId, false)
        .then((res) => {
          if (res && res.repo) {
            this.applyTranslatedRepo(res.repo);
          }
        })
        .catch(() => {
          if (this.currentItem() && this.currentItem().id === targetId) {
            this._updateInlineDigestDOM(cur, false);
          }
        })
        .finally(() => {
          this._autoDigestingIds.delete(targetId);
        });
    }
  }

  applyTranslatedRepo(updatedRepo) {
    const idx = this.items.findIndex((r) => r.id === updatedRepo.id);
    if (idx >= 0) {
      this.items[idx] = { ...this.items[idx], ...updatedRepo };
    }
    this._forEachOtherChannelState((_, state) => {
      const otherIdx = state.items.findIndex((r) => r.id === updatedRepo.id);
      if (otherIdx >= 0) {
        state.items[otherIdx] = { ...state.items[otherIdx], ...updatedRepo };
      }
    });
    const cur = this.currentItem();
    if (cur && cur.id === updatedRepo.id) {
      const card = this._activeCardEl();
      if (card) {
        const sumEl = card.querySelector(".ai-summary-text");
        if (sumEl && updatedRepo.ai_summary) sumEl.textContent = updatedRepo.ai_summary;
        let hlEl = card.querySelector(".ai-highlight-text");
        if (updatedRepo.ai_highlight) {
          if (!hlEl) {
            hlEl = document.createElement("p");
            hlEl.className = "ai-highlight-text";
            card.querySelector(".ai-summary-box").appendChild(hlEl);
          }
          hlEl.textContent = `💡 ${updatedRepo.ai_highlight}`;
        }
        const txBtn = card.querySelector("#card-translate-btn");
        if (txBtn && updatedRepo.ai_readme_zh) {
          txBtn.innerHTML = `${this._translateSvg()}中文解读`;
        }
        this._updateInlineDigestDOM(this.items[idx], false);
      }
    }
  }

  syncSavedState(repoId, isSaved) {
    this._syncSavedState(repoId, Boolean(isSaved));
    const cur = this.currentItem();
    if (cur && cur.id === repoId) {
      this._updateActionButtons();
    }
  }

  syncUnsaved(repoId) {
    this.syncSavedState(repoId, false);
  }

  async translateCurrent(openModal = true) {
    const repo = this.currentItem();
    if (!repo) return;
    const targetId = repo.id;
    const btn = document.getElementById("card-translate-btn");
    if (btn && btn.disabled) return;
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `${this._translateSvg()}翻译中…`;
    }
    if (!openModal && window.innerWidth >= 960) {
      this._updateInlineDigestDOM(repo, true);
    }
    try {
      const res = await api.translateRepo(targetId, false);
      if (res.repo) {
        this.applyTranslatedRepo(res.repo);
      }
      if (openModal && this.onOpenTranslation) {
        this.onOpenTranslation(res.repo || repo, res.translation || {});
      }
    } catch (err) {
      const code = err && err.data && err.data.code;
      if (code === "missing_api_key") {
        this.onToast("请先在设置中填写 DeepSeek API Key");
        this.onOpenSettings();
      } else {
        this.onToast(err.message || "翻译失败");
      }
      if (!openModal && this.currentItem() && this.currentItem().id === targetId) {
        this._updateInlineDigestDOM(this.currentItem(), false);
      }
    } finally {
      const curBtn = document.getElementById("card-translate-btn");
      if (curBtn) {
        curBtn.disabled = false;
        const cur = this.currentItem();
        const hasDigest = Boolean(cur && cur.ai_readme_zh);
        curBtn.innerHTML = `${this._translateSvg()}${hasDigest ? "中文解读" : "翻译解读"}`;
      }
    }
  }

  _markImpressed(repoId) {
    if (!repoId) return;
    this._seenIds.add(repoId);
    if (!this._impressedIds.has(repoId)) {
      this._impressedIds.add(repoId);
      api.interact(repoId, "impression", 0).catch(() => {});
    }
  }

  _startDwell(repoId) {
    this.activeRepoId = repoId;
    this.dwellAccumMs = 0;
    this.dwellResumeTs = document.hidden ? 0 : performance.now();
  }

  _pauseDwell() {
    if (this.dwellResumeTs > 0) {
      this.dwellAccumMs += performance.now() - this.dwellResumeTs;
      this.dwellResumeTs = 0;
    }
  }

  _resumeDwell() {
    if (this.activeRepoId && this.dwellResumeTs === 0) {
      this.dwellResumeTs = performance.now();
    }
  }

  flushCurrentDwell(useBeacon = false) {
    if (!this.activeRepoId) return;
    this._pauseDwell();
    const repoId = this.activeRepoId;
    const ms = Math.round(this.dwellAccumMs);
    this.activeRepoId = null;
    this.dwellAccumMs = 0;
    this.dwellResumeTs = 0;
    if (ms >= 150) {
      if (useBeacon && typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
        const payload = JSON.stringify({ repo_id: repoId, event_type: "dwell", watch_ms: ms, meta: {} });
        navigator.sendBeacon("/api/interact", new Blob([payload], { type: "application/json" }));
        return;
      }
      api.interact(repoId, "dwell", ms).catch(() => {});
    }
  }

  async loadInitial(resetQueue = false) {
    const reqToken = ++this._loadToken;
    const reqChannel = this.activeChannel;
    this.loading = true;
    if (resetQueue) {
      this.flushCurrentDwell();
      this.items = [];
      this.currentIndex = -1;
      this.mediaIndex = 0;
    }
    try {
      const excludeIds = [...new Set([...this.items.map((r) => r.id), ...this._seenIds])];
      const data = await api.getFeed(15, excludeIds, reqChannel);
      if (reqToken !== this._loadToken || reqChannel !== this.activeChannel) return;
      this.poolExhausted = Boolean(data.meta && data.meta.pool_exhausted);
      this.totalActive = Number((data.meta && data.meta.total_active) || 0);
      if (Array.isArray(data.items) && data.items.length > 0) {
        const fresh = data.items.filter((it) => !this._seenIds.has(it.id));
        this.items.push(...fresh);
        if (this.currentIndex === -1 && this.items.length > 0) {
          this.currentIndex = 0;
        }
      }
      if (data.counts && this.onCountsChanged) {
        this.onCountsChanged(data.counts);
      }
      this._saveCurrentChannelState();
      this.render("none");
    } catch (err) {
      if (reqToken === this._loadToken) {
        this.onToast(`加载推荐流失败：${err.message}`);
      }
    } finally {
      if (reqToken === this._loadToken) {
        this.loading = false;
      }
    }
  }

  async _prefetchIfNeeded() {
    if (this.loading || this._prefetchingFeed) return;
    if (this.items.length - this.currentIndex <= 4) {
      const reqToken = this._loadToken;
      const reqChannel = this.activeChannel;
      this._prefetchingFeed = true;
      try {
        const excludeIds = [...new Set([...this.items.map((r) => r.id), ...this._seenIds])];
        const data = await api.getFeed(12, excludeIds, reqChannel);
        if (reqToken !== this._loadToken || reqChannel !== this.activeChannel) return;
        this.poolExhausted = Boolean(data.meta && data.meta.pool_exhausted);
        this.totalActive = Number((data.meta && data.meta.total_active) || this.totalActive);
        if (Array.isArray(data.items) && data.items.length > 0) {
          const existingSet = new Set(this.items.map((r) => r.id));
          const fresh = data.items.filter((it) => !existingSet.has(it.id) && !this._seenIds.has(it.id));
          this.items.push(...fresh);
          this._saveCurrentChannelState();
          this._updateNavButtons();
        }
      } catch (_) {
        // Silent prefetch failure
      } finally {
        this._prefetchingFeed = false;
      }
    }
  }

  currentItem() {
    if (this.currentIndex < 0 || this.currentIndex >= this.items.length) return null;
    return this.items[this.currentIndex];
  }

  next() {
    if (this.items.length === 0) return;
    if (this.currentIndex + 1 >= this.items.length) {
      this._bounce("bottom");
      if (!this.poolExhausted) {
        this._prefetchIfNeeded();
        this.onToast("正在加载更多未看项目…");
      } else {
        this.onToast("当前未看项目已全部刷完，点右上角「刷新」抓取新项目");
      }
      return;
    }
    this.flushCurrentDwell();
    this.currentIndex += 1;
    this.mediaIndex = 0;
    this.render("next");
    this._prefetchIfNeeded();
  }

  prev() {
    if (this.currentIndex <= 0) {
      this._bounce("top");
      return;
    }
    this.flushCurrentDwell();
    this.currentIndex -= 1;
    this.mediaIndex = 0;
    this.render("prev");
  }

  async toggleSaveCurrent() {
    const repo = this.currentItem();
    if (!repo) return;
    const nextSaved = !repo.is_saved;
    const eventType = nextSaved ? "save" : "unsave";
    try {
      const res = await api.interact(repo.id, eventType, 0);
      this._syncSavedState(repo.id, nextSaved);
      if (this.onSavedStateChanged) this.onSavedStateChanged(repo.id, nextSaved);
      if (res.github_starred) {
        this.onToast("已收藏进灵感库，并同步 GitHub Star ★");
      } else if (res.github_star_error) {
        this.onToast(`已收藏进灵感库（${res.github_star_error}）`);
      } else {
        this.onToast(nextSaved ? "已收藏进灵感库" : "已从灵感库移除");
      }
      this._updateActionButtons();
      const health = await api.health();
      if (health.counts && this.onCountsChanged) {
        this.onCountsChanged(health.counts);
      }
    } catch (err) {
      this.onToast(`操作失败：${err.message}`);
    }
  }

  async starCurrentOnGitHub() {
    const repo = this.currentItem();
    if (!repo) return;
    try {
      const res = await api.interact(repo.id, "github_star", 0);
      if (res.github_starred) {
        this._syncSavedState(repo.id, true);
        if (this.onSavedStateChanged) this.onSavedStateChanged(repo.id, true);
        this.onToast(`已在 GitHub 点 Star ★ 并加入灵感库`);
        this._updateActionButtons();
        const health = await api.health();
        if (health.counts && this.onCountsChanged) this.onCountsChanged(health.counts);
      } else {
        this.onToast(res.github_star_error || "请先在设置中配置 GitHub PAT");
        if (!res.github_starred && (res.github_star_error || "").includes("Token")) {
          this.onOpenSettings();
        }
      }
    } catch (err) {
      this.onToast(`同步失败：${err.message}`);
    }
  }

  async dismissCurrent() {
    const repo = this.currentItem();
    if (!repo) return;
    this.activeRepoId = null; // Skip dwell so dismiss acts as clean strong negative signal
    try {
      await api.interact(repo.id, "dismiss", 0);
      this.onToast("已减少此类项目推荐");
      this.items.splice(this.currentIndex, 1);
      if (this.currentIndex >= this.items.length) {
        this.currentIndex = this.items.length - 1;
      }
      this._forEachOtherChannelState((ch, state) => {
        const i = state.items.findIndex((r) => r.id === repo.id);
        if (i >= 0) {
          state.items.splice(i, 1);
          if (state.items.length === 0) {
            delete this._channelStates[ch];
          } else if (i < state.currentIndex) {
            state.currentIndex -= 1;
          } else if (state.currentIndex >= state.items.length) {
            state.currentIndex = state.items.length - 1;
          }
        }
      });
      this.mediaIndex = 0;
      if (this.items.length === 0) {
        await this.loadInitial(false);
      } else {
        this.render("dismiss");
        this._prefetchIfNeeded();
      }
    } catch (err) {
      this.onToast(`操作失败：${err.message}`);
    }
  }

  openCurrentRepo() {
    const repo = this.currentItem();
    if (!repo) return;
    api.interact(repo.id, "open_repo", 0).catch(() => {});
    window.open(repo.html_url, "_blank", "noopener");
  }

  _updateNavButtons() {
    this.prevBtn.disabled = this.currentIndex <= 0;
    this.nextBtn.disabled = this.items.length === 0 || this.currentIndex >= this.items.length - 1;
    this.stageEl.classList.toggle("has-next", this.items.length > 0 && this.currentIndex < this.items.length - 1);
    if (this.items.length > 0 && this.currentIndex >= 0) {
      this.progressEl.textContent = `第 ${this.currentIndex + 1} / ${this.items.length} 个`;
    } else {
      this.progressEl.textContent = "";
    }
  }

  _updateActionButtons() {
    const repo = this.currentItem();
    const saveBtn = this.stageEl.querySelector("#card-save-btn");
      if (saveBtn && repo) {
        saveBtn.classList.toggle("saved", Boolean(repo.is_saved));
        saveBtn.classList.toggle("just-saved", Boolean(repo.is_saved));
        saveBtn.innerHTML = this._heartSvg(Boolean(repo.is_saved)) + (repo.is_saved ? "已收藏" : "收藏");
      }
  }

  _heartSvg(filled) {
    return `<svg class="sf-icon" viewBox="0 0 24 24" fill="${filled ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>`;
  }

  _translateSvg() {
    return `<svg class="sf-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 8l6 6"/><path d="M4 14l6-6 2-3"/><path d="M2 5h12"/><path d="M7 2h1"/><path d="M22 22l-5-10-5 10"/><path d="M14 18h6"/></svg>`;
  }

  _updateMediaView(images) {
    const imgEl = document.getElementById("card-preview-img");
    if (imgEl && images[this.mediaIndex]) {
      imgEl.src = images[this.mediaIndex];
    }
    this.stageEl.querySelectorAll(".media-dot").forEach((dot) => {
      dot.classList.toggle("active", Number(dot.dataset.mediaIdx || 0) === this.mediaIndex);
    });
  }

  render(direction = "none") {
    const repo = this.currentItem();
    this._updateNavButtons();

    if (!repo) {
      this._renderEmptyState();
      return;
    }

    this._markImpressed(repo.id);
    this._startDwell(repo.id);

    const images = Array.isArray(repo.preview_images) && repo.preview_images.length > 0
      ? repo.preview_images
      : [`https://opengraph.githubassets.com/1/${repo.full_name}`];
    if (this.mediaIndex >= images.length) this.mediaIndex = 0;
    const ogFallback = `https://opengraph.githubassets.com/1/${repo.full_name}`;

    const tagsHtml = [
      repo.ai_category ? `<span class="tag-chip cat-chip">${escapeHtml(repo.ai_category)}</span>` : "",
      ...(repo.ai_tags || []).slice(0, 4).map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`),
      repo.license_name ? `<span class="tag-chip">${escapeHtml(repo.license_name)}</span>` : "",
    ]
      .filter(Boolean)
      .join("");

    const demoBtnHtml = repo.homepage
      ? `<a class="btn btn-outline" id="card-demo-btn" href="${escapeHtml(repo.homepage)}" target="_blank" rel="noopener">在线 Demo ↗</a>`
      : "";

    const dotsHtml = images.length > 1
      ? `<div class="media-dots">${images
          .map(
            (_, idx) =>
              `<button class="media-dot ${idx === this.mediaIndex ? "active" : ""}" data-media-idx="${idx}" aria-label="预览图 ${idx + 1}"></button>`
          )
          .join("")}</div>`
      : "";

    const mediaArrowsHtml = images.length > 1
      ? `<button class="media-nav-btn prev" id="media-prev-btn" aria-label="上一张图">‹</button>
         <button class="media-nav-btn next" id="media-next-btn" aria-label="下一张图">›</button>`
      : "";

    // Clean up any stale exiting ghosts from rapid swiping
    this.stageEl.querySelectorAll(".exit-ghost").forEach((g) => g.remove());
    const outgoingCard = this._activeCardEl();
    const shouldAnimate = Boolean(outgoingCard) && (direction === "next" || direction === "prev" || direction === "dismiss");

    if (shouldAnimate && outgoingCard) {
      outgoingCard.querySelectorAll("[id]").forEach((el) => el.removeAttribute("id"));
      outgoingCard.classList.remove("enter-next", "enter-prev", "bounce-top", "bounce-bottom", "is-dragging");
      outgoingCard.style.transform = "";
      outgoingCard.classList.add("exit-ghost", direction === "prev" ? "exit-prev" : direction === "dismiss" ? "exit-dismiss" : "exit-next");
      const removeGhost = () => outgoingCard.remove();
      outgoingCard.addEventListener("animationend", removeGhost, { once: true });
      setTimeout(removeGhost, 420);
    } else {
      this.stageEl.innerHTML = "";
    }

    const enterClass = shouldAnimate ? (direction === "prev" ? "enter-prev" : "enter-next") : "";
    const wrapper = document.createElement("div");
    wrapper.innerHTML = `
      <article class="repo-card ${enterClass}">
        <div class="card-header">
          <div class="reason-row">
            <span class="reason-pill bucket-${escapeHtml(repo.bucket || "early_gem")}">
              ✦ ${escapeHtml(repo.reason_tag || "为你推荐")}
            </span>
            ${repo.language ? `<span class="lang-badge">${escapeHtml(repo.language)}</span>` : ""}
          </div>
          <div class="repo-title-row">
            <h1 class="repo-title">
              <a href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener" id="card-title-link">${escapeHtml(repo.full_name)}</a>
            </h1>
            <span class="repo-star-total">★ ${formatCount(repo.stars)}</span>
          </div>
        </div>

        <div class="card-split">
          <div class="card-visual-col">
            <div class="media-box">
              <img
                id="card-preview-img"
                class="media-img"
                src="${escapeHtml(images[this.mediaIndex])}"
                alt="${escapeHtml(repo.full_name)} 预览图"
                loading="eager"
              />
              ${mediaArrowsHtml}
              ${dotsHtml}
            </div>

            <div class="chart-box" id="card-surge-chart"></div>
            <div class="tags-row">${tagsHtml}</div>
          </div>

          <div class="card-reading-col">
            <div class="ai-summary-box">
              <p class="ai-summary-text">${escapeHtml(repo.ai_summary || repo.description || "暂无简介")}</p>
              ${repo.ai_highlight ? `<p class="ai-highlight-text">💡 ${escapeHtml(repo.ai_highlight)}</p>` : ""}
            </div>

            <div class="inline-digest-box" id="card-inline-digest">
              ${this._buildInlineDigestHtml(repo, false)}
            </div>
          </div>
        </div>

        <div class="card-actions">
          <div class="actions-left">
            <button class="btn btn-save ${repo.is_saved ? "saved" : ""}" id="card-save-btn">
              ${this._heartSvg(Boolean(repo.is_saved))}${repo.is_saved ? "已收藏" : "收藏"}
            </button>
            <button class="btn btn-translate" id="card-translate-btn" title="调用 DeepSeek 翻译简介与 README 核心内容 (T)">
              ${this._translateSvg()}${repo.ai_readme_zh ? "中文解读" : "翻译解读"}
            </button>
            <button class="btn btn-outline" id="card-prompt-btn" title="复制给 AI 助手的一键安装提示词">
              AI 安装
            </button>
            <button class="btn btn-ghost btn-dismiss" id="card-dismiss-btn" title="不感兴趣，少推这类 (X)">
              <svg class="sf-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>
              不感兴趣
            </button>
          </div>
          <div class="actions-right">
            ${demoBtnHtml}
            <a class="btn btn-primary" id="card-open-btn" href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener">
              GitHub
              <svg class="sf-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="7" y1="17" x2="17" y2="7"/><polyline points="7 7 17 7 17 17"/></svg>
            </a>
          </div>
        </div>
      </article>
    `;
    const incomingCard = wrapper.firstElementChild;
    this.stageEl.appendChild(incomingCard);

    // Wire inline digest buttons & trigger silent lookahead translations
    const inlineTrigger = incomingCard.querySelector("#inline-trigger-translate-btn");
    if (inlineTrigger) inlineTrigger.addEventListener("click", () => this.translateCurrent(false));
    const inlineRe = incomingCard.querySelector("#inline-retranslate-btn");
    if (inlineRe) {
      inlineRe.addEventListener("click", async () => {
        const targetId = repo.id;
        this._updateInlineDigestDOM(repo, true);
        try {
          const res = await api.translateRepo(targetId, true);
          if (res.repo) this.applyTranslatedRepo(res.repo);
        } catch (err) {
          this.onToast(err.message || "重新解读失败");
          if (this.currentItem() && this.currentItem().id === targetId) {
            this._updateInlineDigestDOM(this.currentItem(), false);
          }
        }
      });
    }
    this._prefetchUpcomingTranslations();

    // Render SVG Star Surge chart
    const chartEl = document.getElementById("card-surge-chart");
    if (chartEl) {
      renderSurgeChart(chartEl, repo);
    }

    // Wire image fallback & in-place carousel
    const imgEl = document.getElementById("card-preview-img");
    if (imgEl) {
      imgEl.onerror = () => {
        if (imgEl.src !== ogFallback) {
          imgEl.src = ogFallback;
        }
      };
      imgEl.addEventListener("click", () => {
        api.interact(repo.id, "media_interact", 0).catch(() => {});
        this.onOpenLightbox(imgEl.src);
      });
    }

    const prevMedia = document.getElementById("media-prev-btn");
    const nextMedia = document.getElementById("media-next-btn");
    if (prevMedia) {
      prevMedia.addEventListener("click", (e) => {
        e.stopPropagation();
        this.mediaIndex = (this.mediaIndex - 1 + images.length) % images.length;
        api.interact(repo.id, "media_interact", 0).catch(() => {});
        this._updateMediaView(images);
      });
    }
    if (nextMedia) {
      nextMedia.addEventListener("click", (e) => {
        e.stopPropagation();
        this.mediaIndex = (this.mediaIndex + 1) % images.length;
        api.interact(repo.id, "media_interact", 0).catch(() => {});
        this._updateMediaView(images);
      });
    }
    incomingCard.querySelectorAll(".media-dot").forEach((dot) => {
      dot.addEventListener("click", () => {
        this.mediaIndex = Number(dot.dataset.mediaIdx || 0);
        this._updateMediaView(images);
      });
    });

    // Wire footer actions
    document.getElementById("card-save-btn").addEventListener("click", () => this.toggleSaveCurrent());
    document.getElementById("card-translate-btn").addEventListener("click", () => this.translateCurrent(true));
    document.getElementById("card-prompt-btn").addEventListener("click", () => copyAiInstallPrompt(this.currentItem() || repo, this.onToast));
    document.getElementById("card-dismiss-btn").addEventListener("click", () => this.dismissCurrent());

    const openHandler = () => {
      api.interact(repo.id, "open_repo", 0).catch(() => {});
    };
    document.getElementById("card-open-btn").addEventListener("click", openHandler);
    document.getElementById("card-title-link").addEventListener("click", openHandler);
    const demoBtn = document.getElementById("card-demo-btn");
    if (demoBtn) {
      demoBtn.addEventListener("click", () => {
        api.interact(repo.id, "open_demo", 0).catch(() => {});
      });
    }
  }

  renderLoading(message = "正在从 GitHub / HN / Reddit 抓取今日飙升工程…", pct = 15) {
    this._updateNavButtons();
    this.stageEl.innerHTML = `
      <div class="loading-stage-card">
        <div class="empty-icon"><span class="spinning">✦</span></div>
        <h2>正在为你挑选值得一看的开源工程</h2>
        <p style="margin:0;color:var(--text-secondary);font-size:14px;">${escapeHtml(message)}</p>
        <div class="refresh-bar-track">
          <div class="refresh-bar-fill" style="width: ${Math.max(8, Math.min(98, pct))}%;"></div>
        </div>
      </div>
    `;
  }

  _renderEmptyState(errorMsg = "") {
    if (!errorMsg && this.poolExhausted && this.totalActive > 0) {
      const isSubChannel = Boolean(this.activeChannel && this.activeChannel !== "all");
      const activePill = isSubChannel
        ? document.querySelector(`.channel-pill[data-channel="${this.activeChannel}"]`)
        : null;
      const label = activePill ? activePill.textContent : this.activeChannel;
      this.stageEl.innerHTML = `
        <div class="empty-card">
          <div class="empty-icon">✓</div>
          <h2>${isSubChannel ? `「${escapeHtml(label)}」频道已全部刷完` : "当前推荐池已全部刷完"}</h2>
          <p>看过的项目不会再重复推给你。你可以点击「抓取新项目」补充新鲜开源工程，或重置已刷记录再看一遍。</p>
          <div class="empty-actions">
            <button class="btn btn-primary" id="empty-refresh-btn">↻ 抓取新项目</button>
            ${isSubChannel ? `<button class="btn btn-outline" id="empty-back-all-btn">返回「全部推荐」</button>` : ""}
            <button class="btn btn-outline" id="empty-reset-seen-btn">重置已刷记录</button>
          </div>
        </div>
      `;
      document.getElementById("empty-refresh-btn").addEventListener("click", () => this.onTriggerRefresh());
      const backAllBtn = document.getElementById("empty-back-all-btn");
      if (backAllBtn) backAllBtn.addEventListener("click", () => this.setChannel("all"));
      document.getElementById("empty-reset-seen-btn").addEventListener("click", async () => {
        try {
          await api.resetSeen();
          this.onToast("已重置已刷记录，可以重新浏览全部工程");
          await this.reloadAll(true);
        } catch (err) {
          this.onToast(`重置失败：${err.message}`);
        }
      });
      return;
    }

    if (!errorMsg && this.activeChannel && this.activeChannel !== "all") {
      const activePill = document.querySelector(`.channel-pill[data-channel="${this.activeChannel}"]`);
      const label = activePill ? activePill.textContent : this.activeChannel;
      this.stageEl.innerHTML = `
        <div class="empty-card">
          <div class="empty-icon">✦</div>
          <h2>「${escapeHtml(label)}」频道暂无未看项目</h2>
          <p>当前本地池子里暂时没有该频道的未看工程，你可以返回综合推荐或点击刷新补充新项目。</p>
          <div class="empty-actions">
            <button class="btn btn-primary" id="empty-back-all-btn">返回「全部推荐」</button>
            <button class="btn btn-outline" id="empty-refresh-btn">↻ 刷新抓取新项目</button>
          </div>
        </div>
      `;
      document.getElementById("empty-back-all-btn").addEventListener("click", () => this.setChannel("all"));
      document.getElementById("empty-refresh-btn").addEventListener("click", () => this.onTriggerRefresh());
      return;
    }

    this.stageEl.innerHTML = `
      <div class="empty-card">
        <div class="empty-icon">✦</div>
        <h2>${errorMsg ? "暂时没拉取到新项目" : "还没有可刷的项目"}</h2>
        <p>${escapeHtml(
          errorMsg ||
            "点击下方按钮即可立即从 GitHub Trending、Search 黑马榜、Hacker News 与 Reddit 拉取最新热门工程。"
        )}</p>
        <div class="empty-actions">
          <button class="btn btn-primary" id="empty-refresh-btn">↻ 立即抓取项目</button>
          <button class="btn btn-outline" id="empty-demo-btn">先看 10 张演示卡片</button>
        </div>
      </div>
    `;
    document.getElementById("empty-refresh-btn").addEventListener("click", () => this.onTriggerRefresh());
    document.getElementById("empty-demo-btn").addEventListener("click", async () => {
      try {
        await api.seedDemo();
        this.onToast("已加载 10 张演示卡片");
        await this.reloadAll(true);
      } catch (err) {
        this.onToast(`加载演示失败：${err.message}`);
      }
    });
  }
}
