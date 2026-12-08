// Pure SVG Star Surge Curve Renderer

export function formatCount(n) {
  const num = Number(n || 0);
  if (num >= 10000) return `${(num / 1000).toFixed(1)}k`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
  return String(num);
}

export function renderSurgeChart(container, repo) {
  const history = Array.isArray(repo.star_history) && repo.star_history.length >= 2
    ? repo.star_history
    : [
        { date: "近期", stars: Math.max(0, (repo.stars || 0) - (repo.stars_delta_7d || 0)) },
        { date: "当前", stars: repo.stars || 0 },
      ];

  const width = 620;
  const height = 74;
  const padX = 6;
  const padTop = 8;
  const padBottom = 6;
  const innerW = width - padX * 2;
  const innerH = height - padTop - padBottom;

  const vals = history.map((p) => Number(p.stars || 0));
  const minVal = Math.min(...vals);
  const maxVal = Math.max(...vals);
  const span = Math.max(1, maxVal - minVal);

  const coords = history.map((pt, idx) => {
    const x = padX + (idx / Math.max(1, history.length - 1)) * innerW;
    const normY = (Number(pt.stars || 0) - minVal) / span;
    const y = padTop + (1 - normY) * innerH;
    return { x, y, date: pt.date, stars: Number(pt.stars || 0) };
  });

  const linePoints = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const areaPoints = [
    `${coords[0].x.toFixed(1)},${(height - padBottom).toFixed(1)}`,
    linePoints,
    `${coords[coords.length - 1].x.toFixed(1)},${(height - padBottom).toFixed(1)}`,
  ].join(" ");

  const gradId = `surgeGrad-${repo.id || Math.floor(Math.random() * 100000)}`;
  const d24 = Number(repo.stars_delta_24h || 0);
  const d7 = Number(repo.stars_delta_7d || 0);

  const startDate = history[0].date || "";
  const endDate = history[history.length - 1].date || "";

  container.innerHTML = `
    <div class="chart-header">
      <span class="chart-title">Star 飙升曲线 · <span class="chart-hover-val">总计 ${formatCount(repo.stars)}★</span></span>
      <div class="chart-deltas">
        ${d24 > 0 ? `<span class="delta-pill">24h +${formatCount(d24)}</span>` : ""}
        ${d7 > 0 ? `<span class="delta-pill">7天 +${formatCount(d7)}</span>` : ""}
      </div>
    </div>
    <svg class="surge-svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
      <defs>
        <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#007aff" stop-opacity="0.24" />
          <stop offset="100%" stop-color="#007aff" stop-opacity="0.01" />
        </linearGradient>
      </defs>
      <polygon points="${areaPoints}" fill="url(#${gradId})" />
      <polyline
        fill="none"
        stroke="#007aff"
        stroke-width="2.4"
        stroke-linecap="round"
        stroke-linejoin="round"
        points="${linePoints}"
      />
      <circle
        class="chart-active-dot"
        cx="${coords[coords.length - 1].x.toFixed(1)}"
        cy="${coords[coords.length - 1].y.toFixed(1)}"
        r="4"
        fill="#007aff"
        stroke="var(--bg-card)"
        stroke-width="2"
      />
    </svg>
    <div class="chart-dates">
      <span>${startDate}</span>
      <span>${endDate}</span>
    </div>
  `;

  // Lightweight scrub interaction over SVG
  const svg = container.querySelector(".surge-svg");
  const dot = container.querySelector(".chart-active-dot");
  const hoverLabel = container.querySelector(".chart-hover-val");
  if (svg && dot && hoverLabel) {
    const updateScrub = (clientX) => {
      const rect = svg.getBoundingClientRect();
      if (!rect.width) return;
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const idx = Math.round(ratio * (coords.length - 1));
      const pt = coords[idx];
      dot.setAttribute("cx", pt.x.toFixed(1));
      dot.setAttribute("cy", pt.y.toFixed(1));
      hoverLabel.textContent = `${pt.date} · ${formatCount(pt.stars)}★`;
    };
    svg.addEventListener("mousemove", (e) => updateScrub(e.clientX));
    svg.addEventListener("mouseleave", () => {
      const last = coords[coords.length - 1];
      dot.setAttribute("cx", last.x.toFixed(1));
      dot.setAttribute("cy", last.y.toFixed(1));
      hoverLabel.textContent = `总计 ${formatCount(repo.stars)}★`;
    });
  }
}
