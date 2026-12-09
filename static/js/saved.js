// Saved Inspiration Gallery controller

import { api } from "./api.js";
import { formatCount } from "./chart.js";
import { copyAiInstallPrompt } from "./prompt.js";

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export class SavedController {
  constructor(opts) {
    this.searchEl = document.getElementById("saved-search-input");
    this.pillsEl = document.getElementById("saved-category-pills");
    this.gridEl = document.getElementById("saved-grid");
    this.onToast = opts.onToast;
    this.onCountsChanged = opts.onCountsChanged;
    this.onOpenTranslation = opts.onOpenTranslation;
    this.onOpenSettings = opts.onOpenSettings;
    this.onItemRemoved = opts.onItemRemoved;
    this.onItemTranslated = opts.onItemTranslated;

    this.activeCategory = "全部";
    this.query = "";
    this.items = [];
    this._searchTimer = null;

    this.searchEl.addEventListener("input", () => {
      clearTimeout(this._searchTimer);
      this._searchTimer = setTimeout(() => {
        this.query = this.searchEl.value.trim();
        this.load();
      }, 220);
    });
  }

  async load() {
    try {
      const data = await api.getSaved(this.activeCategory, this.query);
      this.items = data.items || [];
      this._renderPills(data.categories || [], data.total || 0);
      this._renderGrid(this.items);
    } catch (err) {
      this.onToast(`加载灵感库失败：${err.message}`);
    }
  }

  _renderPills(categories, total) {
    const allPills = [{ category: "全部", count: total }, ...categories];
    this.pillsEl.innerHTML = allPills
      .map(
        (c) => `
          <button class="cat-pill ${this.activeCategory === c.category ? "active" : ""}" data-cat="${escapeHtml(c.category)}">
            ${escapeHtml(c.category)} (${c.count})
          </button>
        `
      )
      .join("");

    this.pillsEl.querySelectorAll(".cat-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.activeCategory = btn.dataset.cat || "全部";
        this.load();
      });
    });
  }

  _renderGrid(items) {
    if (items.length === 0) {
      this.gridEl.innerHTML = `
        <div class="empty-card" style="grid-column: 1 / -1;">
          <div class="empty-icon">♡</div>
          <h2>灵感库还是空的</h2>
          <p>在「发现」页刷到喜欢的开源项目时点击「收藏」（或按快捷键 S），它们会自动按类别整理到这里。</p>
        </div>
      `;
      return;
    }

    this.gridEl.innerHTML = items
      .map((repo) => {
        const thumb =
          (repo.preview_images && repo.preview_images[0]) ||
          `https://opengraph.githubassets.com/1/${repo.full_name}`;
        const og = `https://opengraph.githubassets.com/1/${repo.full_name}`;
        return `
          <article class="saved-card">
            <img
              class="saved-thumb"
              src="${escapeHtml(thumb)}"
              alt="${escapeHtml(repo.full_name)}"
              loading="lazy"
              onerror="if(this.src!=='${escapeHtml(og)}')this.src='${escapeHtml(og)}';"
            />
            <div class="saved-card-body">
              <div class="saved-card-head">
                <a class="saved-card-title" href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener">${escapeHtml(repo.full_name)}</a>
                <span class="repo-star-total">★ ${formatCount(repo.stars)}</span>
              </div>
              <p class="saved-card-summary">${escapeHtml(repo.ai_summary || repo.description || "")}</p>
              <div class="tags-row">
                <span class="tag-chip cat-chip">${escapeHtml(repo.saved_category || repo.ai_category || "未分类")}</span>
                ${repo.language ? `<span class="tag-chip">${escapeHtml(repo.language)}</span>` : ""}
                ${repo.github_starred ? `<span class="tag-chip" style="color:var(--apple-green);background:var(--apple-green-soft);">★ 已同步 GitHub</span>` : ""}
              </div>
            </div>
            <div class="saved-card-footer">
              <div class="saved-footer-left">
                <button class="btn btn-tint" style="padding:5px 10px;font-size:12px;" data-translate-id="${repo.id}">
                  ${repo.ai_readme_zh ? "中文解读" : "翻译解读"}
                </button>
                <button class="btn btn-outline" style="padding:5px 10px;font-size:12px;" data-prompt-id="${repo.id}">
                  AI 安装指令
                </button>
                <a class="btn btn-outline" style="padding:5px 10px;font-size:12px;" href="${escapeHtml(repo.html_url)}" target="_blank" rel="noopener">GitHub ↗</a>
              </div>
              <button class="btn btn-ghost btn-dismiss" style="padding:5px 9px;font-size:12px;" data-remove-id="${repo.id}">移除</button>
            </div>
          </article>
        `;
      })
      .join("");

    this.gridEl.querySelectorAll("[data-translate-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.translateId);
        const repo = this.items.find((r) => r.id === id);
        if (!repo) return;
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "翻译中…";
        try {
          const res = await api.translateRepo(id, false);
          if (res.repo) {
            const idx = this.items.findIndex((r) => r.id === id);
            if (idx >= 0) this.items[idx] = { ...this.items[idx], ...res.repo };
            if (this.onItemTranslated) this.onItemTranslated(res.repo);
          }
          btn.textContent = "中文解读";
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

    this.gridEl.querySelectorAll("[data-prompt-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.dataset.promptId);
        const repo = this.items.find((r) => r.id === id);
        if (repo) copyAiInstallPrompt(repo, this.onToast);
      });
    });

    this.gridEl.querySelectorAll("[data-remove-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.removeId);
        try {
          await api.deleteSaved(id);
          if (this.onItemRemoved) this.onItemRemoved(id);
          this.onToast("已从灵感库移除");
          await this.load();
          const health = await api.health();
          if (health.counts && this.onCountsChanged) this.onCountsChanged(health.counts);
        } catch (err) {
          this.onToast(`移除失败：${err.message}`);
        }
      });
    });
  }
}
