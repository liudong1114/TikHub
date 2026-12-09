// API helper module for TikHub SPA

async function requestJSON(url, options = {}) {
  const resp = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  let data = null;
  try {
    data = await resp.json();
  } catch (_) {
    data = {};
  }
  if (!resp.ok) {
    const msg = (data && (data.message || data.error)) || `HTTP ${resp.status}`;
    const err = new Error(msg);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export const api = {
  health() {
    return requestJSON("/api/health");
  },
  getSettings() {
    return requestJSON("/api/settings");
  },
  saveSettings(payload) {
    return requestJSON("/api/settings", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  testAI(payload) {
    return requestJSON("/api/settings/test-ai", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  coldStart(payload) {
    return requestJSON("/api/cold-start", {
      method: "POST",
      body: JSON.stringify(payload || {}),
    });
  },
  startRefresh() {
    return requestJSON("/api/refresh", { method: "POST", body: "{}" });
  },
  refreshStatus() {
    return requestJSON("/api/refresh/status");
  },
  seedDemo() {
    return requestJSON("/api/demo-seed", { method: "POST", body: "{}" });
  },
  getFeed(limit = 15, excludeIds = [], channel = "all") {
    const params = new URLSearchParams({ limit: String(limit) });
    if (channel && channel !== "all") {
      params.set("channel", channel);
    }
    if (excludeIds.length > 0) {
      params.set("exclude_ids", excludeIds.join(","));
    }
    return requestJSON(`/api/feed?${params.toString()}`);
  },
  interact(repoId, eventType, watchMs = 0, meta = {}) {
    return requestJSON("/api/interact", {
      method: "POST",
      body: JSON.stringify({
        repo_id: repoId,
        event_type: eventType,
        watch_ms: Math.round(watchMs || 0),
        meta,
      }),
    });
  },
  resetSeen() {
    return requestJSON("/api/feed/reset-seen", { method: "POST", body: "{}" });
  },
  resetProfile() {
    return requestJSON("/api/profile/reset", { method: "POST", body: "{}" });
  },
  pruneStorage() {
    return requestJSON("/api/storage/prune", { method: "POST", body: "{}" });
  },
  translateRepo(repoId, force = false) {
    return requestJSON(`/api/repos/${repoId}/translate`, {
      method: "POST",
      body: JSON.stringify({ force }),
    });
  },
  translateRepoSummary(repoId) {
    return requestJSON(`/api/repos/${repoId}/translate-summary`, {
      method: "POST",
      body: "{}",
    });
  },
  translateBatch() {
    return requestJSON("/api/translate/batch", { method: "POST", body: "{}" });
  },
  getSaved(category = "", query = "") {
    const params = new URLSearchParams();
    if (category && category !== "全部") params.set("category", category);
    if (query) params.set("q", query);
    const qs = params.toString();
    return requestJSON(`/api/saved${qs ? "?" + qs : ""}`);
  },
  deleteSaved(repoId) {
    return requestJSON(`/api/saved/${repoId}`, { method: "DELETE" });
  },
  searchRepos(query, sort = "quality") {
    return requestJSON("/api/search", {
      method: "POST",
      body: JSON.stringify({ query, sort }),
    });
  },
  getRepoDetail(repoId) {
    return requestJSON(`/api/repos/${repoId}/detail`);
  },
};
