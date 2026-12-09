// Main TikHub SPA entry point

import { api } from "./api.js";
import { FeedController } from "./feed.js";
import { copyAiInstallPrompt } from "./prompt.js";
import { SavedController } from "./saved.js";
import { SearchController } from "./search.js";
import { SettingsController } from "./settings.js";

const toastContainer = document.getElementById("toast-container");
const poolBadge = document.getElementById("pool-badge");
const savedCountBadge = document.getElementById("saved-count-badge");
const refreshBtn = document.getElementById("btn-refresh");
const refreshSpinner = document.getElementById("refresh-spinner");
const refreshBanner = document.getElementById("refresh-banner");
const refreshMsg = document.getElementById("refresh-message");
const refreshBar = document.getElementById("refresh-bar-fill");
const lightboxModal = document.getElementById("lightbox-modal");
const lightboxImg = document.getElementById("lightbox-img");
const translateModal = document.getElementById("translate-modal");
const translateRepoName = document.getElementById("translate-repo-name");
const translateBody = document.getElementById("translate-body");
let activeTranslateRepo = null;

function escHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderTranslationBody(tx) {
  const feats = Array.isArray(tx.features) && tx.features.length > 0
    ? `<div class="settings-group">
         <p class="translate-section-label">核心特性</p>
         <ul class="translate-features">${tx.features.map((f) => `<li>${escHtml(f)}</li>`).join("")}</ul>
       </div>`
    : "";
  const quickstart = tx.quickstart
    ? `<div class="settings-group">
         <p class="translate-section-label">快速上手</p>
         <pre class="translate-code">${escHtml(tx.quickstart)}</pre>
       </div>`
    : "";

  translateBody.innerHTML = `
    <div class="translate-summary-card">
      <p class="translate-summary-title">${escHtml(tx.summary || "")}</p>
      ${tx.highlight ? `<p style="margin:0 0 8px;font-size:13px;color:var(--apple-blue);font-weight:600;">💡 ${escHtml(tx.highlight)}</p>` : ""}
      ${tx.overview ? `<p class="translate-overview">${escHtml(tx.overview)}</p>` : ""}
    </div>
    ${feats}
    ${quickstart}
  `;
}

function openTranslationSheet(repo, tx) {
  activeTranslateRepo = repo;
  translateRepoName.textContent = repo.full_name || "";
  renderTranslationBody(tx || {});
  translateModal.classList.remove("hidden");
}

function closeTranslationModal() {
  translateModal.classList.add("hidden");
  activeTranslateRepo = null;
}

document.getElementById("btn-close-translate").addEventListener("click", closeTranslationModal);
document.getElementById("btn-done-translate").addEventListener("click", closeTranslationModal);
translateModal.addEventListener("click", (e) => {
  if (e.target === translateModal) closeTranslationModal();
});

document.getElementById("btn-retranslate").addEventListener("click", async () => {
  if (!activeTranslateRepo) return;
  const btn = document.getElementById("btn-retranslate");
  btn.disabled = true;
  btn.textContent = "翻译中…";
  try {
    const res = await api.translateRepo(activeTranslateRepo.id, true);
    if (res.repo && feedCtrl) {
      feedCtrl.applyTranslatedRepo(res.repo);
      if (searchCtrl) searchCtrl.applyTranslatedRepo(res.repo);
      activeTranslateRepo = res.repo;
    }
    renderTranslationBody(res.translation || {});
    showToast("已重新翻译并更新缓存");
  } catch (err) {
    showToast(err.message || "重新翻译失败");
  } finally {
    btn.disabled = false;
    btn.textContent = "↻ 重新翻译";
  }
});

document.getElementById("btn-copy-ai-prompt-modal").addEventListener("click", () => {
  if (activeTranslateRepo) {
    copyAiInstallPrompt(activeTranslateRepo, showToast);
  }
});

function showToast(message) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  toastContainer.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 2600);
}

function updateCounts(counts) {
  if (!counts) return;
  if (poolBadge) {
    const active = Number(counts.real_active || 0) || Number(counts.demo_active || 0);
    poolBadge.textContent = counts.real_active > 0 ? `${active} 个工程` : `${active} 个演示`;
  }
  savedCountBadge.textContent = String(counts.saved || 0);
}

function openLightbox(src) {
  lightboxImg.src = src;
  lightboxModal.classList.remove("hidden");
}

function closeLightbox() {
  lightboxModal.classList.add("hidden");
  lightboxImg.src = "";
}

document.getElementById("btn-close-lightbox").addEventListener("click", closeLightbox);
lightboxModal.addEventListener("click", (e) => {
  if (e.target === lightboxModal) closeLightbox();
});

let feedCtrl = null;
let savedCtrl = null;
let searchCtrl = null;
let settingsCtrl = null;
let activeEventSource = null;

function setRefreshUi(running, message = "", current = 0, total = 0) {
  refreshBtn.disabled = running;
  refreshSpinner.classList.toggle("spinning", running);
  let pct = 15;
  if (total > 0) {
    pct = Math.max(15, Math.min(98, Math.round((current / total) * 100)));
  }
  if (running) {
    if (feedCtrl && feedCtrl.items.length === 0) {
      refreshBanner.classList.add("hidden");
      feedCtrl.renderLoading(message || "正在聚合开源项目…", pct);
    } else {
      refreshBanner.classList.remove("hidden");
      refreshMsg.textContent = message || "正在刷新…";
      refreshBar.style.width = `${pct}%`;
    }
  } else {
    refreshBar.style.width = "100%";
    setTimeout(() => {
      refreshBanner.classList.add("hidden");
    }, 650);
  }
}

function attachRefreshStream() {
  if (activeEventSource) {
    activeEventSource.close();
    activeEventSource = null;
  }
  const es = new EventSource("/api/refresh/stream");
  activeEventSource = es;

  es.onmessage = (evt) => {
    try {
      const data = JSON.parse(evt.data);
      if (data.running) {
        setRefreshUi(true, data.message, data.current, data.total);
      } else {
        setRefreshUi(false);
        es.close();
        activeEventSource = null;
        if (data.stage === "completed") {
          showToast(data.message || "刷新完成");
          feedCtrl.reloadAll();
        } else if (data.stage === "error") {
          showToast(data.message || "刷新失败");
          if (feedCtrl.items.length === 0) {
            feedCtrl._renderEmptyState(data.message || "网络或 API 暂不可用");
          }
        }
      }
    } catch (_) {
      // ignore malformed event
    }
  };

  es.onerror = () => {
    es.close();
    activeEventSource = null;
    setRefreshUi(false);
  };
}

async function triggerRefresh() {
  try {
    setRefreshUi(true, "正在启动刷新任务…", 0, 0);
    await api.startRefresh();
    attachRefreshStream();
  } catch (err) {
    if (err.status === 409) {
      attachRefreshStream();
    } else {
      setRefreshUi(false);
      showToast(`无法刷新：${err.message}`);
    }
  }
}

settingsCtrl = new SettingsController({
  onToast: showToast,
  onFeedNeedReload: (clearSeen = false) => feedCtrl.reloadAll(Boolean(clearSeen)),
  onSettingsChanged: (cfg) => {
    feedCtrl.setTranslateConfig(cfg);
    if (searchCtrl) searchCtrl.setTranslateConfig(cfg);
  },
});

feedCtrl = new FeedController({
  onToast: showToast,
  onCountsChanged: updateCounts,
  onOpenSettings: () => settingsCtrl.open(),
  onTriggerRefresh: triggerRefresh,
  onOpenLightbox: openLightbox,
  onOpenTranslation: openTranslationSheet,
  onSavedStateChanged: (id, isSaved) => {
    if (searchCtrl) searchCtrl.syncSavedState(id, isSaved);
  },
});

searchCtrl = new SearchController({
  onToast: showToast,
  onCountsChanged: updateCounts,
  onOpenTranslation: openTranslationSheet,
  onOpenSettings: () => settingsCtrl.open(),
  onOpenLightbox: openLightbox,
  onEnterSearch: () => feedCtrl.flushCurrentDwell(),
  onExitSearch: () => {
    const cur = feedCtrl.currentItem();
    if (cur) feedCtrl._startDwell(cur.id);
  },
  onSavedStateChanged: (id, isSaved) => feedCtrl.syncSavedState(id, isSaved),
});

savedCtrl = new SavedController({
  onToast: showToast,
  onCountsChanged: updateCounts,
  onOpenTranslation: openTranslationSheet,
  onOpenSettings: () => settingsCtrl.open(),
  onItemRemoved: (id) => {
    feedCtrl.syncUnsaved(id);
    if (searchCtrl) searchCtrl.syncSavedState(id, false);
  },
  onItemTranslated: (updatedRepo) => {
    if (feedCtrl) feedCtrl.applyTranslatedRepo(updatedRepo);
    if (searchCtrl) searchCtrl.applyTranslatedRepo(updatedRepo);
  },
});

// Tab switching
const tabBtns = document.querySelectorAll(".tab-btn");
function switchTab(tabName) {
  tabBtns.forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.getElementById("view-feed").classList.toggle("active", tabName === "feed");
  document.getElementById("view-saved").classList.toggle("active", tabName === "saved");

  if (tabName === "saved") {
    feedCtrl.flushCurrentDwell();
    savedCtrl.load();
  } else if (!searchCtrl || !searchCtrl.isSearchActive()) {
    const cur = feedCtrl.currentItem();
    if (cur) feedCtrl._startDwell(cur.id);
  }
}

tabBtns.forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});
document.getElementById("brand-home").addEventListener("click", () => {
  switchTab("feed");
  if (searchCtrl) searchCtrl.exitSearch();
});
document.getElementById("btn-settings").addEventListener("click", () => settingsCtrl.open());
refreshBtn.addEventListener("click", triggerRefresh);

// Global keyboard shortcuts (only when no modal or input focused)
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!lightboxModal.classList.contains("hidden")) {
      closeLightbox();
      return;
    }
    if (!translateModal.classList.contains("hidden")) {
      closeTranslationModal();
      return;
    }
    if (settingsCtrl.isOpen()) {
      settingsCtrl.close();
      return;
    }
    if (
      document.getElementById("view-feed").classList.contains("active") &&
      searchCtrl &&
      searchCtrl.isSearchActive()
    ) {
      searchCtrl.exitSearch();
      return;
    }
  }
  if (
    settingsCtrl.isOpen() ||
    !translateModal.classList.contains("hidden") ||
    !lightboxModal.classList.contains("hidden")
  ) {
    return;
  }
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  if (tag === "INPUT" || tag === "TEXTAREA") return;
  if (!document.getElementById("view-feed").classList.contains("active")) return;

  if (e.key === "/" && searchCtrl) {
    e.preventDefault();
    searchCtrl.focusInput();
    return;
  }
  if (searchCtrl && searchCtrl.isSearchActive()) return;

  feedCtrl.handleKeydown(e);
});

window.addEventListener("beforeunload", () => {
  feedCtrl.flushCurrentDwell(true);
});

// Boot: truly zero-click — auto-fetch if database has no items yet
(async function init() {
  if (new URLSearchParams(window.location.search).get("desktop") === "1") {
    document.body.classList.add("is-desktop");
  }
  try {
    const health = await api.health();
    updateCounts(health.counts);
    feedCtrl.setTranslateConfig({
      hasLlmKey: Boolean(health.has_llm_key),
      autoTranslate: health.auto_translate !== false,
    });
    if (searchCtrl) {
      searchCtrl.setTranslateConfig({
        hasLlmKey: Boolean(health.has_llm_key),
        autoTranslate: health.auto_translate !== false,
      });
    }
    const totalAvailable =
      Number((health.counts && health.counts.real_active) || 0) +
      Number((health.counts && health.counts.demo_active) || 0);

    if (health.refresh && health.refresh.running) {
      setRefreshUi(true, health.refresh.message, health.refresh.current, health.refresh.total);
      attachRefreshStream();
      if (totalAvailable > 0) {
        await feedCtrl.loadInitial(false);
      }
      return;
    }

    if (totalAvailable === 0) {
      await triggerRefresh();
      return;
    }
  } catch (_) {
    // ignore
  }
  await feedCtrl.loadInitial(false);
})();
