// Intent-to-Repo Natural Language Search & Quality Leaderboard controller

import { api } from "./api.js";
import { formatCount } from "./chart.js";
import { copyAiInstallPrompt } from "./prompt.js";

const RECENT_STORAGE_KEY = "tikhub_recent_searches";

const EXAMPLE_INTENTS = [
  "本地 PDF 转 Markdown 工具",
  "macOS 菜单栏番茄钟",
  "开源个人记账自托管",
  "本地语音转文字字幕生成",
];

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function qualityTierClass(score) {
  const val = Number(score || 0);
  if (val >= 78) return "tier-high";
  if (val >= 58) return "tier-mid";
  return "tier-low";
}

export class SearchController {
  constructor(opts) {
    this.formEl = document.getElementById("intent-search-form");
    this.inputEl = document.getElementById("intent-search-input");
    this.clearBtn = document.getElementById("intent-search-clear");
    this.submitBtn = document.getElementById("intent-search-submit");
    this.panelEl = document.getElementById("search-results-panel");
    this.channelBarEl = document.getElementById("channel-bar");
    this.feedLayoutEl = document.querySelector(".feed-layout");
    this.shortcutHintEl = document.querySelector("#view-feed .shortcut-hint");

    this.onToast = opts.onToast;
    this.onCountsChanged = opts.onCountsChanged;
    this.onOpenTranslation = opts.onOpenTranslation;
    this.onOpenSettings = opts.onOpenSettings;
    this.onOpenLightbox = opts.onOpenLightbox;
    this.onEnterSearch = opts.onEnterSearch;
    this.onExitSearch = opts.onExitSearch;
    this.onSavedStateChanged = opts.onSavedStateChanged;

    this.isActive = false;
    this.query = "";
    this.sort = "quality";
    this.items = [];
    this.meta = null;
    this.loading = false;
    this._searchToken = 0;
    this.hasLlmKey = false;
    this.autoTranslate = true;
    this.expandedIds = new Set();
    this._detailLoadedIds = new Set();
    this._detailLoadingIds = new Set();
    this._digestLoadingIds = new Set();
    this._mediaIndexes = {};
    this._readmeExcerpts = {};

    this._bindEvents();
  }

  setTranslateConfig({ hasLlmKey, autoTranslate }) {
    if (typeof hasLlmKey === "boolean") this.hasLlmKey = hasLlmKey;
    if (typeof autoTranslate === "boolean") this.autoTranslate = autoTranslate;
  }

  _bindEvents() {
    if (!this.formEl) return;

    this.formEl.addEventListener("submit", (e) => {
      e.preventDefault();
      this.submit(this.inputEl.value);
    });

    this.inputEl.addEventListener("input", () => {
      this._updateClearButton();
    });

    this.clearBtn.addEventListener("click", () => {
      this.inputEl.value = "";
      this._updateClearButton();
      if (this.isActive) {
        this.exitSearch();
      } else {
        this.inputEl.focus();
      }
    });
  }

  _updateClearButton() {
    if (!this.clearBtn) return;
    const hasText = Boolean(this.inputEl.value.trim());
    this.clearBtn.classList.toggle("hidden", !hasText && !this.isActive);
  }

  _loadRecentSearches() {
    try {
      const raw = localStorage.getItem(RECENT_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string" && x.trim()) : [];
    } catch (_) {
      return [];
    }
  }

  _saveRecentSearch(q) {
    const clean = (q || "").trim();
    if (!clean) return;
    try {
      const prev = this._loadRecentSearches().filter((x) => x !== clean);
      const next = [clean, ...prev].slice(0, 6);
      localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(next));
    } catch (_) {
      // ignore storage errors
    }
  }

  isSearchActive() {
    return this.isActive;
  }

  focusInput() {
    if (!this.inputEl) return;
    this.inputEl.focus();
    this.inputEl.select();
  }

  _setSearchModeVisibility(active) {
    this.isActive = active;
    if (this.channelBarEl) this.channelBarEl.classList.toggle("hidden", active);
    if (this.feedLayoutEl) this.feedLayoutEl.classList.toggle("hidden", active);
    if (this.shortcutHintEl) this.shortcutHintEl.classList.toggle("hidden", active);
    if (this.panelEl) this.panelEl.classList.toggle("hidden", !active);
    this._updateClearButton();
  }

  exitSearch() {
    if (!this.isActive) return;
    this._searchToken += 1;
    this.loading = false;
    if (this.submitBtn) {
      this.submitBtn.disabled = false;
      this.submitBtn.textContent = "找项目";
    }
    this._setSearchModeVisibility(false);
    if (this.onExitSearch) this.onExitSearch();
  }

  syncSavedState(repoId, isSaved) {
    let changed = false;
    for (let i = 0; i < this.items.length; i++) {
      if (this.items[i].id === repoId) {
        this.items[i] = { ...this.items[i], is_saved: Boolean(isSaved) };
        changed = true;
      }
    }
    if (changed && this.isActive && this.panelEl) {
      const btn = this.panelEl.querySelector(`[data-search-save-id="${repoId}"]`);
      if (btn) {
        btn.classList.toggle("saved", Boolean(isSaved));
        btn.textContent = isSaved ? "♥ 已收藏" : "♡ 收藏";
      }
    }
  }

  applyTranslatedRepo(updatedRepo) {
    if (!updatedRepo) return;
    let changed = false;
    for (let i = 0; i < this.items.length; i++) {
      if (this.items[i].id === updatedRepo.id) {
        this.items[i] = {
          ...this.items[i],
          ai_summary: updatedRepo.ai_summary || this.items[i].ai_summary,
          ai_highlight: updatedRepo.ai_highlight || this.items[i].ai_highlight,
          ai_readme_zh: updatedRepo.ai_readme_zh || this.items[i].ai_readme_zh,
          ai_translated: true,
        };
        changed = true;
      }
    }
    if (changed && this.isActive && !this.loading) {
      const repo = this.items.find((r) => r.id === updatedRepo.id);
      const card = this.panelEl.querySelector(`[data-search-card-id="${updatedRepo.id}"]`);
      if (repo && card) {
        const sumEl = card.querySelector(".search-card-summary");
        if (sumEl && repo.ai_summary) sumEl.textContent = repo.ai_summary;
        const txBtn = card.querySelector(`[data-search-translate-id="${updatedRepo.id}"]`);
        if (txBtn && repo.ai_readme_zh) txBtn.textContent = "中文解读";
        if (this.expandedIds.has(updatedRepo.id)) {
          this._refreshCardDetailDOM(updatedRepo.id);
        }
      }
    }
  }

  _getSortedItems() {
    const list = [...this.items];
    if (this.sort === "stars") {
      list.sort((a, b) => (b.stars || 0) - (a.stars || 0) || (b.quality_score || 0) - (a.quality_score || 0));
    } else if (this.sort === "recent") {
      list.sort((a, b) => String(b.pushed_at || "").localeCompare(String(a.pushed_at || "")) || (b.quality_score || 0) - (a.quality_score || 0));
    } else if (this.sort === "gem") {
      const gemScore = (r) => {
        const stars = Number(r.stars || 0);
        const rel = Number((r.quality_breakdown && r.quality_breakdown.relevance) || 50);
        const act = Number((r.quality_breakdown && r.quality_breakdown.activity) || 50);
        const bonus = stars <= 3500 ? 22 : stars <= 10000 ? 10 : 0;
        return rel * 0.55 + act * 0.25 + bonus + Number(r.quality_score || 0) * 0.2;
      };
      list.sort((a, b) => gemScore(b) - gemScore(a));
    } else {
      list.sort((a, b) => (b.quality_score || 0) - (a.quality_score || 0) || (b.stars || 0) - (a.stars || 0));
    }
    return list;
  }

  async submit(rawQuery) {
    const clean = (rawQuery || "").trim();
    if (!clean) {
      this.onToast("先输入你想找的工具或想实现的功能");
      this.focusInput();
      return;
    }

    this.inputEl.value = clean;
    this.query = clean;
    this.sort = "quality";
    this.expandedIds.clear();
    this._saveRecentSearch(clean);

    if (!this.isActive && this.onEnterSearch) {
      this.onEnterSearch();
    }
    this._setSearchModeVisibility(true);

    const token = ++this._searchToken;
    this.loading = true;
    if (this.submitBtn) {
      this.submitBtn.disabled = true;
      this.submitBtn.textContent = "检索中…";
    }
    this._renderLoading(clean);

    try {
      const res = await api.searchRepos(clean, "quality");
      if (token !== this._searchToken) return;
      this.items = Array.isArray(res.items) ? res.items : [];
      this.meta = {
        ai_used: Boolean(res.ai_used),
        search_plan: res.search_plan || {},
        rate_limited: Boolean(res.rate_limited),
      };
      this._renderResults();
    } catch (err) {
      if (token !== this._searchToken) return;
      this.items = [];
      this.meta = null;
      this._renderError(err.message || "搜索失败，请检查网络或代理设置");
    } finally {
      if (token === this._searchToken) {
        this.loading = false;
        if (this.submitBtn) {
          this.submitBtn.disabled = false;
          this.submitBtn.textContent = "找项目";
        }
      }
    }
  }

  _renderLoading(queryText) {
    this.panelEl.innerHTML = `
      <div class="search-results-header">
        <div class="search-header-top">
          <button type="button" class="btn btn-outline" id="search-back-btn">← 返回推荐流</button>
          <span class="search-status-pill">✦ 正在让 AI 理解你的模糊想法、优化搜索提示词并检索 GitHub…</span>
        </div>
        <p class="search-intent-line">原始输入：<strong>${escapeHtml(queryText)}</strong></p>
      </div>
      <div class="search-rank-list">
        ${[1, 2, 3]
          .map(
            () => `
          <div class="search-skeleton-card">
            <div class="skeleton-line short"></div>
            <div class="skeleton-line wide"></div>
            <div class="skeleton-line mid"></div>
          </div>
        `
          )
          .join("")}
      </div>
    `;
    const backBtn = document.getElementById("search-back-btn");
    if (backBtn) backBtn.addEventListener("click", () => this.exitSearch());
  }

  _renderError(errMsg) {
    this._renderEmptyOrError(errMsg, true);
  }

  _renderEmptyOrError(message, isError = false) {
    const recents = this._loadRecentSearches().filter((q) => q !== this.query);
    const chips = [...new Set([...EXAMPLE_INTENTS, ...recents])].slice(0, 6);
    this.panelEl.innerHTML = `
      <div class="search-results-header">
        <div class="search-header-top">
          <button type="button" class="btn btn-outline" id="search-back-btn">← 返回推荐流</button>
        </div>
      </div>
      <div class="empty-card" style="max-width: 680px; margin: 18px auto;">
        <div class="empty-icon">${isError ? "!" : "⌕"}</div>
        <h2>${isError ? "搜索遇到一点问题" : "暂时没有找到匹配的高质量工程"}</h2>
        <p>${escapeHtml(message)}</p>
        <div class="search-example-chips">
          ${chips
            .map(
              (c) => `<button type="button" class="chip-btn" data-example-query="${escapeHtml(c)}">${escapeHtml(c)}</button>`
            )
            .join("")}
        </div>
        <div class="empty-actions" style="margin-top: 14px;">
          <button type="button" class="btn btn-primary" id="search-retry-btn">重新搜索</button>
          <button type="button" class="btn btn-outline" id="search-empty-back-btn">返回推荐流</button>
        </div>
      </div>
    `;
    const back1 = document.getElementById("search-back-btn");
    const back2 = document.getElementById("search-empty-back-btn");
    const retry = document.getElementById("search-retry-btn");
    if (back1) back1.addEventListener("click", () => this.exitSearch());
    if (back2) back2.addEventListener("click", () => this.exitSearch());
    if (retry) retry.addEventListener("click", () => this.submit(this.query));
    this.panelEl.querySelectorAll("[data-example-query]").forEach((btn) => {
      btn.addEventListener("click", () => this.submit(btn.dataset.exampleQuery));
    });
  }

  _renderResults() {
    const plan = (this.meta && this.meta.search_plan) || {};
    const queries = Array.isArray(plan.queries) ? plan.queries : [];
    const rateLimited = Boolean(this.meta && this.meta.rate_limited);

    if (!this.items || this.items.length === 0) {
      const hint = rateLimited
        ? "GitHub 未认证搜索请求暂时达到频率上限，且本地库暂无匹配项目。可在「设置」填写 GitHub PAT 或稍后再试。"
        : "可以换几个更具体的英文关键词或功能描述再试一次。";
      this._renderEmptyOrError(hint, rateLimited);
      return;
    }

    const sorted = this._getSortedItems();
    const sortOptions = [
      { id: "quality", label: "综合质量" },
      { id: "stars", label: "最高 Star" },
      { id: "recent", label: "最近活跃" },
      { id: "gem", label: "低星宝藏" },
    ];

    const queryChipsHtml = queries
      .map(
        (q) =>
          `<button type="button" class="search-query-chip clickable" data-direct-query="${escapeHtml(q)}" title="点击按此检索词重新搜索">${escapeHtml(q)}</button>`
      )
      .join("");
    const optimizedPrompt = plan.optimized_prompt || plan.intent_summary || this.query;
    const refinements = Array.isArray(plan.suggested_refinements) ? plan.suggested_refinements : [];
    const refinementsHtml = refinements
      .map(
        (r) =>
          `<button type="button" class="search-refinement-chip" data-refine-dir="${escapeHtml(r)}">+ ${escapeHtml(r)}</button>`
      )
      .join("");

    const cardsHtml = sorted
      .map((repo, idx) => {
        const qb = repo.quality_breakdown || {};
        const score = Number(repo.quality_score || 0);
        const tierCls = qualityTierClass(score);
        const fitBadge = repo.fit_tag
          ? `<span class="search-fit-tag">${escapeHtml(repo.fit_tag)}</span>`
          : "";
        const demoBtn = repo.homepage
          ? `<a class="btn btn-outline" style="padding:5px 10px;font-size:12px;" href="${escapeHtml(repo.homepage)}" target="_blank" rel="noopener">Demo ↗</a>`
          : "";
        const isExpanded = this.expandedIds.has(repo.id);

        return `
          <article class="search-rank-card" data-search-card-id="${repo.id}">
            <div class="search-card-top">
              <div class="search-card-title-group">
                <span class="rank-badge ${idx < 3 ? "top-rank" : ""}">#${idx + 1}</span>
                <span class="quality-score-pill ${tierCls}">质量 ${score}</span>
                ${fitBadge}
                <a class="search-repo-name" href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener">${escapeHtml(repo.full_name)}</a>
              </div>
              <div class="search-card-stats">
                ${repo.language ? `<span class="lang-badge">${escapeHtml(repo.language)}</span>` : ""}
                <span class="repo-star-total">★ ${formatCount(repo.stars)}</span>
                <span class="search-activity-chip">${escapeHtml(repo.activity_label || "")}</span>
                ${repo.license_name ? `<span class="tag-chip">${escapeHtml(repo.license_name)}</span>` : ""}
              </div>
            </div>

            <p class="search-card-summary expandable" data-search-toggle-area="${repo.id}" title="点击展开或收起详情">${escapeHtml(repo.ai_summary || repo.description || "暂无简介")}</p>

            <div class="match-reason-strip expandable" data-search-toggle-area="${repo.id}" title="点击展开或收起详情">
              <span>✦ <strong>匹配理由：</strong>${escapeHtml(repo.match_reason || "")}</span>
            </div>

            <div class="search-card-bottom">
              <div class="quality-breakdown-row">
                <span>契合 <strong>${qb.relevance ?? "--"}</strong></span>
                <span>活跃 <strong>${qb.activity ?? "--"}</strong></span>
                <span>热度 <strong>${qb.popularity ?? "--"}</strong></span>
                <span>工程 <strong>${qb.engineering ?? "--"}</strong></span>
              </div>
              <div class="search-card-actions">
                <button type="button" class="btn btn-outline btn-expand" style="padding:5px 10px;font-size:12px;" data-search-expand-id="${repo.id}">
                  ${isExpanded ? "收起详情 ▴" : "展开详情 ▾"}
                </button>
                <button type="button" class="btn btn-save ${repo.is_saved ? "saved" : ""}" style="padding:5px 10px;font-size:12px;" data-search-save-id="${repo.id}">
                  ${repo.is_saved ? "♥ 已收藏" : "♡ 收藏"}
                </button>
                <button type="button" class="btn btn-tint" style="padding:5px 10px;font-size:12px;" data-search-translate-id="${repo.id}">
                  ${repo.ai_readme_zh ? "中文解读" : "翻译解读"}
                </button>
                <button type="button" class="btn btn-outline" style="padding:5px 10px;font-size:12px;" data-search-prompt-id="${repo.id}">
                  AI 安装
                </button>
                ${demoBtn}
                <a class="btn btn-primary" style="padding:5px 11px;font-size:12px;" href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener">GitHub ↗</a>
              </div>
            </div>

            <div class="search-card-detail ${isExpanded ? "" : "hidden"}" data-search-detail-id="${repo.id}">
              ${isExpanded ? this._buildDetailHtml(repo) : ""}
            </div>
          </article>
        `;
      })
      .join("");

    this.panelEl.innerHTML = `
      <div class="search-results-header">
        <div class="search-header-top">
          <button type="button" class="btn btn-outline" id="search-back-btn">← 返回推荐流</button>
          <div class="search-meta-badges">
            <span class="search-status-pill">${this.meta && this.meta.ai_used ? "✦ DeepSeek 语义精选" : "关键词质量筛选"} · 共 ${sorted.length} 个候选</span>
            ${rateLimited ? `<span class="search-warn-pill">GitHub 检索接近限流，已结合本地库结果</span>` : ""}
          </div>
        </div>
        <div class="search-ai-optimize-box">
          <div class="search-opt-row">
            <div class="search-opt-text">
              <span class="search-opt-label">✦ AI 优化搜索提示词：</span>${escapeHtml(optimizedPrompt)}
            </div>
            <button type="button" class="btn btn-outline search-opt-apply" id="search-apply-opt-btn">填入微调</button>
          </div>
          ${
            refinementsHtml
              ? `<div class="search-refinements-row"><span>继续细化：</span>${refinementsHtml}</div>`
              : ""
          }
        </div>
        <div class="search-header-sub">
          <div class="search-plan-line">
            <span>需求理解：<strong>${escapeHtml(plan.intent_summary || this.query)}</strong></span>
            ${queryChipsHtml ? `<span class="search-query-chips">检索词：${queryChipsHtml}</span>` : ""}
          </div>
          <div class="search-sort-pills" role="tablist" aria-label="质量排序方式">
            ${sortOptions
              .map(
                (opt) =>
                  `<button type="button" class="channel-pill ${this.sort === opt.id ? "active" : ""}" data-search-sort="${opt.id}">${opt.label}</button>`
              )
              .join("")}
          </div>
        </div>
      </div>
      <div class="search-rank-list">
        ${cardsHtml}
      </div>
    `;

    document.getElementById("search-back-btn").addEventListener("click", () => this.exitSearch());

    const applyOptBtn = document.getElementById("search-apply-opt-btn");
    if (applyOptBtn) {
      applyOptBtn.addEventListener("click", () => {
        this.inputEl.value = optimizedPrompt;
        this._updateClearButton();
        this.focusInput();
      });
    }

    this.panelEl.querySelectorAll("[data-direct-query]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.submit(btn.dataset.directQuery || "");
      });
    });

    this.panelEl.querySelectorAll("[data-refine-dir]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dir = btn.dataset.refineDir || "";
        const base = plan.intent_summary || this.query;
        this.submit(`${base}，${dir}`);
      });
    });

    this.panelEl.querySelectorAll("[data-search-sort]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.sort = btn.dataset.searchSort || "quality";
        this._renderResults();
      });
    });

    this.panelEl.querySelectorAll("[data-search-save-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.searchSaveId);
        const repo = this.items.find((r) => r.id === id);
        if (!repo) return;
        const nextSaved = !repo.is_saved;
        btn.disabled = true;
        try {
          const res = await api.interact(id, nextSaved ? "save" : "unsave", 0);
          this.syncSavedState(id, nextSaved);
          if (this.onSavedStateChanged) this.onSavedStateChanged(id, nextSaved);
          if (res.github_starred) {
            this.onToast("已收藏进灵感库，并同步 GitHub Star ★");
          } else {
            this.onToast(nextSaved ? "已收藏进灵感库" : "已从灵感库移除");
          }
          const health = await api.health();
          if (health.counts && this.onCountsChanged) this.onCountsChanged(health.counts);
        } catch (err) {
          this.onToast(`操作失败：${err.message}`);
        } finally {
          btn.disabled = false;
        }
      });
    });

    this.panelEl.querySelectorAll("[data-search-translate-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.searchTranslateId);
        const repo = this.items.find((r) => r.id === id);
        if (!repo) return;
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "翻译中…";
        try {
          const res = await api.translateRepo(id, false);
          if (res.repo) {
            this.applyTranslatedRepo(res.repo);
          }
          if (this.onOpenTranslation) {
            this.onOpenTranslation(res.repo || repo, res.translation || {});
          }
        } catch (err) {
          btn.textContent = origText;
          const code = err && err.data && err.data.code;
          if (code === "missing_api_key") {
            this.onToast("请先在设置中填写 DeepSeek API Key");
            if (this.onOpenSettings) this.onOpenSettings();
          } else {
            this.onToast(err.message || "翻译失败");
          }
        } finally {
          btn.disabled = false;
        }
      });
    });

    this.panelEl.querySelectorAll("[data-search-prompt-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.dataset.searchPromptId);
        const repo = this.items.find((r) => r.id === id);
        if (repo) copyAiInstallPrompt(repo, this.onToast);
      });
    });

    this.panelEl.querySelectorAll("[data-search-expand-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.dataset.searchExpandId);
        this._toggleExpand(id);
      });
    });

    this.panelEl.querySelectorAll("[data-search-toggle-area]").forEach((el) => {
      el.addEventListener("click", () => {
        const id = Number(el.dataset.searchToggleArea);
        this._toggleExpand(id);
      });
    });

    this.expandedIds.forEach((id) => {
      const box = this.panelEl.querySelector(`[data-search-detail-id="${id}"]`);
      if (box) this._bindDetailEvents(id, box);
    });
  }

  _formatSize(kb) {
    const val = Number(kb || 0);
    if (!val) return "";
    if (val >= 1024) return `${(val / 1024).toFixed(1)} MB`;
    return `${val} KB`;
  }

  _buildDetailHtml(repo) {
    const og = `https://opengraph.githubassets.com/1/${repo.full_name}`;
    const images = Array.isArray(repo.preview_images) && repo.preview_images.length > 0
      ? repo.preview_images
      : [og];
    let mediaIdx = Number(this._mediaIndexes[repo.id] || 0);
    if (mediaIdx >= images.length) mediaIdx = 0;

    const mediaArrows = images.length > 1
      ? `<button type="button" class="media-nav-btn prev" data-detail-media-prev="${repo.id}" aria-label="上一张图">‹</button>
         <button type="button" class="media-nav-btn next" data-detail-media-next="${repo.id}" aria-label="下一张图">›</button>`
      : "";
    const dotsHtml = images.length > 1
      ? `<div class="media-dots">${images
          .map(
            (_, idx) =>
              `<button type="button" class="media-dot ${idx === mediaIdx ? "active" : ""}" data-detail-media-dot="${repo.id}:${idx}"></button>`
          )
          .join("")}</div>`
      : "";

    const createdYm = repo.created_at ? String(repo.created_at).slice(0, 7) : "";
    const sizeText = this._formatSize(repo.repo_size);
    const metricsList = [
      `★ ${formatCount(repo.stars || 0)} Stars`,
      `⑂ ${formatCount(repo.forks || 0)} Forks`,
      typeof repo.open_issues === "number" ? `${formatCount(repo.open_issues)} Issues` : "",
      sizeText ? `体积 ${sizeText}` : "",
      createdYm ? `创建于 ${createdYm}` : "",
      repo.activity_label || "",
      repo.license_name ? `协议 ${repo.license_name}` : "",
    ].filter(Boolean);

    const allTags = [...new Set([...(repo.ai_tags || []), ...(repo.topics || [])])].slice(0, 8);
    const tagsHtml = allTags.map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`).join("");

    const tx = repo.ai_readme_zh;
    const isDetailLoading = this._detailLoadingIds.has(repo.id);
    const isDigestLoading = this._digestLoadingIds.has(repo.id);
    const excerpt = this._readmeExcerpts[repo.id] || "";
    const cloneCmd = `git clone https://github.com/${repo.full_name}.git`;

    let digestHtml = "";
    if (tx && (tx.overview || (tx.features && tx.features.length) || tx.quickstart)) {
      const feats = Array.isArray(tx.features) && tx.features.length
        ? `<ul class="inline-digest-list">${tx.features.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>`
        : "";
      const quick = tx.quickstart
        ? `<div class="search-quickstart-wrap">
             <div class="inline-digest-head" style="margin-bottom:4px;">
               <span>快速上手命令</span>
               <button type="button" class="btn btn-ghost" style="padding:2px 8px;font-size:11px;" data-detail-copy-quick="${repo.id}">复制</button>
             </div>
             <pre class="translate-code">${escapeHtml(tx.quickstart)}</pre>
           </div>`
        : "";
      digestHtml = `
        <div class="inline-digest-head">
          <span>✦ DeepSeek 中文深度解读</span>
          <button type="button" class="btn btn-ghost" style="padding:2px 8px;font-size:11.5px;" data-detail-retranslate="${repo.id}">刷新解读</button>
        </div>
        ${tx.overview ? `<p class="inline-digest-overview">${escapeHtml(tx.overview)}</p>` : ""}
        ${feats}
        ${quick}
      `;
    } else if (isDigestLoading) {
      digestHtml = `
        <div class="inline-digest-head"><span>✦ DeepSeek 中文深度解读</span></div>
        <p class="inline-digest-overview">正在阅读 README 并提炼功能亮点、适用场景与安装方法…</p>
      `;
    } else {
      digestHtml = `
        <div class="inline-digest-head">
          <span>README 摘要${isDetailLoading ? "（正在抓取项目截图与文档…）" : ""}</span>
          <button type="button" class="btn btn-tint" style="padding:3px 10px;font-size:11.5px;" data-detail-translate-now="${repo.id}">立即生成中文解读</button>
        </div>
        <p class="inline-digest-overview" style="white-space:pre-line;">${escapeHtml(
          excerpt || (isDetailLoading ? "正在从 GitHub 拉取 README 文档与真实演示截图…" : "暂无 README 文本摘要，可点击右上角生成中文深度解读。")
        )}</p>
      `;
    }

    const origDescHtml = repo.description && repo.description !== repo.ai_summary
      ? `<div class="search-detail-orig-desc">
           <span class="search-orig-label">GitHub 原始简介：</span>${escapeHtml(repo.description)}
         </div>`
      : "";

    return `
      <div class="search-detail-grid">
        <div class="search-detail-left">
          <div class="search-detail-media">
            <img
              class="media-img"
              data-detail-img="${repo.id}"
              src="${escapeHtml(images[mediaIdx])}"
              alt="${escapeHtml(repo.full_name)} 预览图"
              loading="lazy"
            />
            ${mediaArrows}
            ${dotsHtml}
          </div>
          <div class="search-detail-metrics">
            ${metricsList.map((m) => `<span class="search-metric-pill">${escapeHtml(m)}</span>`).join("")}
          </div>
          ${tagsHtml ? `<div class="tags-row">${tagsHtml}</div>` : ""}
          <div class="search-clone-row">
            <code>${escapeHtml(cloneCmd)}</code>
            <button type="button" class="btn btn-outline" style="padding:3px 9px;font-size:11.5px;" data-detail-copy-clone="${repo.id}">复制 clone</button>
          </div>
        </div>
        <div class="search-detail-right">
          <div class="search-detail-digest">
            ${digestHtml}
          </div>
          ${origDescHtml}
        </div>
      </div>
    `;
  }

  _bindDetailEvents(repoId, box) {
    const repo = this.items.find((r) => r.id === repoId);
    if (!repo || !box) return;

    const og = `https://opengraph.githubassets.com/1/${repo.full_name}`;
    const images = Array.isArray(repo.preview_images) && repo.preview_images.length > 0
      ? repo.preview_images
      : [og];

    const imgEl = box.querySelector(`[data-detail-img="${repoId}"]`);
    if (imgEl) {
      imgEl.onerror = () => {
        if (imgEl.src !== og) imgEl.src = og;
      };
      imgEl.addEventListener("click", () => {
        if (this.onOpenLightbox) this.onOpenLightbox(imgEl.src);
      });
    }

    const prevBtn = box.querySelector(`[data-detail-media-prev="${repoId}"]`);
    const nextBtn = box.querySelector(`[data-detail-media-next="${repoId}"]`);
    const updateImg = () => {
      const idx = Number(this._mediaIndexes[repoId] || 0);
      if (imgEl && images[idx]) imgEl.src = images[idx];
      box.querySelectorAll("[data-detail-media-dot]").forEach((d) => {
        const dotIdx = Number(String(d.dataset.detailMediaDot || "").split(":")[1] || 0);
        d.classList.toggle("active", dotIdx === idx);
      });
    };
    if (prevBtn) {
      prevBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const cur = Number(this._mediaIndexes[repoId] || 0);
        this._mediaIndexes[repoId] = (cur - 1 + images.length) % images.length;
        updateImg();
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const cur = Number(this._mediaIndexes[repoId] || 0);
        this._mediaIndexes[repoId] = (cur + 1) % images.length;
        updateImg();
      });
    }
    box.querySelectorAll("[data-detail-media-dot]").forEach((dot) => {
      dot.addEventListener("click", () => {
        this._mediaIndexes[repoId] = Number(String(dot.dataset.detailMediaDot || "").split(":")[1] || 0);
        updateImg();
      });
    });

    const copyCloneBtn = box.querySelector(`[data-detail-copy-clone="${repoId}"]`);
    if (copyCloneBtn) {
      copyCloneBtn.addEventListener("click", async () => {
        const cmd = `git clone https://github.com/${repo.full_name}.git`;
        try {
          await navigator.clipboard.writeText(cmd);
          this.onToast("已复制 git clone 命令");
        } catch (_) {
          this.onToast(cmd);
        }
      });
    }

    const copyQuickBtn = box.querySelector(`[data-detail-copy-quick="${repoId}"]`);
    if (copyQuickBtn && repo.ai_readme_zh && repo.ai_readme_zh.quickstart) {
      copyQuickBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(repo.ai_readme_zh.quickstart);
          this.onToast("已复制快速上手命令");
        } catch (_) {
          this.onToast("复制失败，请手动选中命令");
        }
      });
    }

    const triggerTranslate = async (force = false) => {
      if (this._digestLoadingIds.has(repoId)) return;
      this._digestLoadingIds.add(repoId);
      this._refreshCardDetailDOM(repoId);
      try {
        const res = await api.translateRepo(repoId, force);
        if (res.repo) this.applyTranslatedRepo(res.repo);
      } catch (err) {
        const code = err && err.data && err.data.code;
        if (code === "missing_api_key") {
          this.onToast("请先在设置中填写 DeepSeek API Key");
          if (this.onOpenSettings) this.onOpenSettings();
        } else {
          this.onToast(err.message || "生成中文解读失败");
        }
      } finally {
        this._digestLoadingIds.delete(repoId);
        this._refreshCardDetailDOM(repoId);
      }
    };

    const txNowBtn = box.querySelector(`[data-detail-translate-now="${repoId}"]`);
    if (txNowBtn) txNowBtn.addEventListener("click", () => triggerTranslate(false));

    const reTxBtn = box.querySelector(`[data-detail-retranslate="${repoId}"]`);
    if (reTxBtn) reTxBtn.addEventListener("click", () => triggerTranslate(true));
  }

  _refreshCardDetailDOM(repoId) {
    if (!this.isActive || this.loading) return;
    const repo = this.items.find((r) => r.id === repoId);
    const box = this.panelEl.querySelector(`[data-search-detail-id="${repoId}"]`);
    if (!repo || !box || !this.expandedIds.has(repoId)) return;
    box.innerHTML = this._buildDetailHtml(repo);
    this._bindDetailEvents(repoId, box);
  }

  async _toggleExpand(repoId) {
    const repo = this.items.find((r) => r.id === repoId);
    const box = this.panelEl.querySelector(`[data-search-detail-id="${repoId}"]`);
    const btn = this.panelEl.querySelector(`[data-search-expand-id="${repoId}"]`);
    if (!repo || !box) return;

    if (this.expandedIds.has(repoId)) {
      this.expandedIds.delete(repoId);
      box.classList.add("hidden");
      if (btn) btn.textContent = "展开详情 ▾";
      return;
    }

    this.expandedIds.add(repoId);
    box.classList.remove("hidden");
    if (btn) btn.textContent = "收起详情 ▴";
    this._refreshCardDetailDOM(repoId);

    // Fetch real README screenshots & clean excerpt on first expand
    if (!this._detailLoadedIds.has(repoId) && !this._detailLoadingIds.has(repoId)) {
      this._detailLoadingIds.add(repoId);
      this._refreshCardDetailDOM(repoId);
      api
        .getRepoDetail(repoId)
        .then((res) => {
          this._detailLoadedIds.add(repoId);
          if (res && res.readme_excerpt) {
            this._readmeExcerpts[repoId] = res.readme_excerpt;
          }
          if (res && res.repo) {
            const idx = this.items.findIndex((r) => r.id === repoId);
            if (idx >= 0) {
              this.items[idx] = { ...this.items[idx], ...res.repo };
            }
          }
        })
        .catch(() => {})
        .finally(() => {
          this._detailLoadingIds.delete(repoId);
          this._refreshCardDetailDOM(repoId);
        });
    }

    // Silently auto-load DeepSeek Chinese digest if configured and not yet translated
    if (
      this.hasLlmKey &&
      this.autoTranslate &&
      !repo.ai_readme_zh &&
      !this._digestLoadingIds.has(repoId)
    ) {
      this._digestLoadingIds.add(repoId);
      this._refreshCardDetailDOM(repoId);
      api
        .translateRepo(repoId, false)
        .then((res) => {
          if (res && res.repo) this.applyTranslatedRepo(res.repo);
        })
        .catch(() => {})
        .finally(() => {
          this._digestLoadingIds.delete(repoId);
          this._refreshCardDetailDOM(repoId);
        });
    }
  }
}
