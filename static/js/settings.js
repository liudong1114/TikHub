// Settings Modal & Cold-Start Sync controller

import { api } from "./api.js";

const PRESETS = {
  deepseek: {
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    embModel: "",
  },
  openai: {
    baseUrl: "https://api.openai.com/v1",
    model: "gpt-4o-mini",
    embModel: "text-embedding-3-small",
  },
  siliconflow: {
    baseUrl: "https://api.siliconflow.cn/v1",
    model: "deepseek-ai/DeepSeek-V3",
    embModel: "",
  },
};

export class SettingsController {
  constructor(opts) {
    this.modal = document.getElementById("settings-modal");
    this.onToast = opts.onToast;
    this.onFeedNeedReload = opts.onFeedNeedReload;
    this.onSettingsChanged = opts.onSettingsChanged;

    this.elBase = document.getElementById("set-llm-base");
    this.elModel = document.getElementById("set-llm-model");
    this.elKey = document.getElementById("set-llm-key");
    this.elEmb = document.getElementById("set-emb-model");
    this.elKeyHint = document.getElementById("hint-llm-key");
    this.elTestStatus = document.getElementById("test-ai-status");

    this.elGhUser = document.getElementById("set-gh-user");
    this.elGhToken = document.getElementById("set-gh-token");
    this.elGhHint = document.getElementById("hint-gh-token");
    this.elColdSummary = document.getElementById("cold-start-summary");
    this.elAutoStar = document.getElementById("set-auto-star");
    this.elAutoTranslate = document.getElementById("set-auto-translate");
    this.elProxy = document.getElementById("set-proxy-url");
    this.elStorageStats = document.getElementById("storage-stats-text");

    this._bindEvents();
  }

  _bindEvents() {
    document.getElementById("btn-close-settings").addEventListener("click", () => this.close());
    document.getElementById("btn-cancel-settings").addEventListener("click", () => this.close());
    this.modal.addEventListener("click", (e) => {
      if (e.target === this.modal) this.close();
    });

    const presetBtns = this.modal.querySelectorAll("[data-preset]");
    presetBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = PRESETS[btn.dataset.preset];
        if (!p) return;
        presetBtns.forEach((b) => b.classList.toggle("active", b === btn));
        this.elBase.value = p.baseUrl;
        this.elModel.value = p.model;
        this.elEmb.value = p.embModel;
        this.elTestStatus.className = "inline-status";
        this.elTestStatus.textContent = `已切换至 ${btn.textContent} (${p.model})`;
      });
    });

    document.getElementById("btn-test-ai").addEventListener("click", async () => {
      this.elTestStatus.className = "inline-status";
      this.elTestStatus.textContent = "正在测试连通性…";
      try {
        const res = await api.testAI({
          llm_base_url: this.elBase.value.trim(),
          llm_model: this.elModel.value.trim(),
          llm_api_key: this.elKey.value.trim(),
          proxy_url: this.elProxy.value.trim(),
        });
        this.elTestStatus.className = "inline-status ok";
        this.elTestStatus.textContent = res.message;
      } catch (err) {
        this.elTestStatus.className = "inline-status err";
        this.elTestStatus.textContent = err.message;
      }
    });

    document.getElementById("btn-translate-batch").addEventListener("click", async () => {
      const btn = document.getElementById("btn-translate-batch");
      // Auto-save unsaved key/base_url first if user just pasted it
      if (this.elKey.value.trim()) {
        await api.saveSettings({
          llm_base_url: this.elBase.value.trim(),
          llm_model: this.elModel.value.trim(),
          llm_api_key: this.elKey.value.trim(),
          proxy_url: this.elProxy.value.trim(),
        });
        this.elKey.value = "";
        this.elKeyHint.textContent = "已配置";
        if (this.onSettingsChanged) {
          this.onSettingsChanged({
            hasLlmKey: true,
            autoTranslate: this.elAutoTranslate ? this.elAutoTranslate.checked : true,
          });
        }
      }
      btn.disabled = true;
      btn.textContent = "翻译中…";
      this.elTestStatus.className = "inline-status";
      this.elTestStatus.textContent = "正在调用 DeepSeek 翻译已有英文项目…";
      try {
        const res = await api.translateBatch();
        this.elTestStatus.className = "inline-status ok";
        this.elTestStatus.textContent = res.message + (res.remaining > 0 ? `（还有 ${res.remaining} 个待翻译）` : "");
        this.onToast(res.message);
        if (this.onFeedNeedReload) this.onFeedNeedReload();
      } catch (err) {
        this.elTestStatus.className = "inline-status err";
        this.elTestStatus.textContent = err.message;
        this.onToast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "翻译已有项目";
      }
    });

    document.getElementById("btn-cold-start").addEventListener("click", async () => {
      const username = this.elGhUser.value.trim();
      if (!username) {
        this.onToast("请先输入你的 GitHub 用户名");
        return;
      }
      const btn = document.getElementById("btn-cold-start");
      btn.disabled = true;
      btn.textContent = "同步中…";
      try {
        const res = await api.coldStart({
          github_username: username,
          github_token: this.elGhToken.value.trim(),
          proxy_url: this.elProxy.value.trim(),
        });
        this.onToast(res.message);
        this._renderColdSummary(res.summary);
        if (this.onFeedNeedReload) this.onFeedNeedReload();
      } catch (err) {
        this.onToast(`冷启动失败：${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "同步冷启动";
      }
    });

    document.getElementById("btn-prune-storage").addEventListener("click", async () => {
      try {
        const res = await api.pruneStorage();
        this._renderStorageStats(res.storage);
        const delRepos = (res.pruned && res.pruned.deleted_repos) || 0;
        this.onToast(`已清理 ${delRepos} 条旧缓存，当前数据库 ${(res.storage && res.storage.db_size_human) || ""}`);
        if (this.onFeedNeedReload) this.onFeedNeedReload();
      } catch (err) {
        this.onToast(`清理失败：${err.message}`);
      }
    });

    document.getElementById("btn-reset-seen").addEventListener("click", async () => {
      try {
        await api.resetSeen();
        this.onToast("已重置已刷记录，可以重新浏览全部工程");
        if (this.onFeedNeedReload) this.onFeedNeedReload(true);
      } catch (err) {
        this.onToast(`重置失败：${err.message}`);
      }
    });

    document.getElementById("btn-reset-profile").addEventListener("click", async () => {
      try {
        await api.resetProfile();
        this._renderColdSummary(null);
        this.onToast("已重置兴趣画像，推荐流将恢复多元综合推荐");
        if (this.onFeedNeedReload) this.onFeedNeedReload();
      } catch (err) {
        this.onToast(`重置画像失败：${err.message}`);
      }
    });

    document.getElementById("btn-load-demo-from-settings").addEventListener("click", async () => {
      try {
        await api.seedDemo();
        this.onToast("已加载演示卡片");
        this.close();
        if (this.onFeedNeedReload) this.onFeedNeedReload();
      } catch (err) {
        this.onToast(`加载失败：${err.message}`);
      }
    });

    document.getElementById("btn-save-settings").addEventListener("click", () => this.save());
  }

  _renderStorageStats(storage) {
    if (!this.elStorageStats || !storage) return;
    this.elStorageStats.textContent = `数据库 ${storage.db_size_human} · ${storage.repos} 个项目（已收藏 ${storage.saved_repos}）`;
  }

  _renderColdSummary(summary) {
    if (!summary || !summary.username) {
      this.elColdSummary.classList.add("hidden");
      return;
    }
    const langs = (summary.top_languages || []).join(" · ") || "多元";
    const topics = (summary.top_topics || []).slice(0, 5).join(", ");
    this.elColdSummary.classList.remove("hidden");
    this.elColdSummary.innerHTML = `
      已为 <strong>@${summary.username}</strong> 建立冷启动画像（采样 ${summary.starred_sampled || 0} 个 Star）：
      常看语言 <strong>${langs}</strong>${topics ? ` · 关注方向：${topics}` : ""}
    `;
  }

  async open() {
    this.elTestStatus.textContent = "";
    this.elKey.value = "";
    this.elGhToken.value = "";
    try {
      const s = await api.getSettings();
      this.elBase.value = s.llm_base_url || "https://api.deepseek.com/v1";
      this.elModel.value = s.llm_model || "deepseek-chat";
      this.elEmb.value = s.embedding_model || "";
      this.elKeyHint.textContent = s.has_llm_api_key ? `已配置 (${s.llm_api_key_masked})` : "未配置";
      this.elGhUser.value = s.github_username || "";
      this.elGhHint.textContent = s.has_github_token ? `已配置 (${s.github_token_masked})` : "未配置";
      this.elAutoStar.checked = Boolean(s.auto_github_star);
      if (this.elAutoTranslate) {
        this.elAutoTranslate.checked = s.auto_translate !== false;
      }
      this.elProxy.value = s.proxy_url || "";
      this._renderColdSummary(s.cold_start_summary);
      this._renderStorageStats(s.storage);
      const curBase = (this.elBase.value || "").trim().replace(/\/+$/, "");
      this.modal.querySelectorAll("[data-preset]").forEach((btn) => {
        const p = PRESETS[btn.dataset.preset];
        btn.classList.toggle("active", Boolean(p && p.baseUrl === curBase));
      });
    } catch (err) {
      this.onToast(`读取设置失败：${err.message}`);
    }
    this.modal.classList.remove("hidden");
  }

  close() {
    this.modal.classList.add("hidden");
  }

  isOpen() {
    return !this.modal.classList.contains("hidden");
  }

  async save() {
    const payload = {
      llm_base_url: this.elBase.value.trim(),
      llm_model: this.elModel.value.trim(),
      embedding_model: this.elEmb.value.trim(),
      github_username: this.elGhUser.value.trim(),
      auto_github_star: this.elAutoStar.checked,
      auto_translate: this.elAutoTranslate ? this.elAutoTranslate.checked : true,
      proxy_url: this.elProxy.value.trim(),
    };
    if (this.elKey.value.trim()) {
      payload.llm_api_key = this.elKey.value.trim();
    }
    if (this.elGhToken.value.trim()) {
      payload.github_token = this.elGhToken.value.trim();
    }

    try {
      await api.saveSettings(payload);
      if (this.onSettingsChanged) {
        const health = await api.health();
        this.onSettingsChanged({
          hasLlmKey: Boolean(health.has_llm_key),
          autoTranslate: Boolean(health.auto_translate),
        });
      }
      this.onToast("设置已保存");
      this.close();
    } catch (err) {
      this.onToast(`保存失败：${err.message}`);
    }
  }
}
