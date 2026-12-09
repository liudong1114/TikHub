"""Refresh orchestration pipeline and optional demo seed data."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import queue
import threading
from typing import Any, Dict, List, Optional

from tikhub.ai_client import analyze_repo_with_ai, fetch_embedding, heuristic_analyze_repo
from tikhub.db import Database, utc_now_iso
from tikhub.enrichment import hydrate_candidate, og_image_url
from tikhub.http_client import HttpClient
from tikhub.recommender import extract_repo_features
from tikhub.sources import collect_all_candidates


def _make_curve(days: int, end_stars: int, recent_surge: int, flat_before: bool = False) -> List[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    points: List[Dict[str, Any]] = []
    start_stars = max(1, end_stars - recent_surge * (1 if flat_before else 3))
    steps = 7
    for i in range(steps):
        day_offset = int(days * (steps - 1 - i) / max(1, steps - 1))
        dt = (now - timedelta(days=day_offset)).strftime("%Y-%m-%d")
        if i == steps - 1:
            val = end_stars
        elif flat_before and i < steps - 2:
            val = int(start_stars + (end_stars - recent_surge - start_stars) * (i / max(1, steps - 2)))
        else:
            progress = (i / float(steps - 1)) ** 2.2
            val = int(start_stars + (end_stars - start_stars) * progress)
        points.append({"date": dt, "stars": max(1, val)})
    return points


def seed_demo_repos(db: Database) -> int:
    """Insert 10 realistic sample GitHub cards so users can try the UI immediately."""
    samples = [
        {
            "full_name": "browser-use/browser-use",
            "description": "Make websites accessible for AI agents",
            "language": "Python",
            "topics": ["ai", "agents", "browser-automation", "playwright"],
            "license_name": "MIT",
            "stars": 14800,
            "forks": 1120,
            "stars_delta_24h": 420,
            "stars_delta_7d": 2950,
            "surge_score": 0.94,
            "bucket": "viral_hit",
            "ai_summary": "让 AI Agent 像真人一样看懂网页元素并自动点击、填表完成复杂任务。",
            "ai_highlight": "结合视觉标注与 DOM 提取，几行 Python 就能驱动浏览器干活",
            "ai_category": "AI / Agent",
            "ai_tags": ["AI Agent", "浏览器自动化", "Python", "Playwright"],
            "ai_quality_score": 0.92,
            "sources": ["github_trending_daily", "hackernews"],
            "star_history": _make_curve(28, 14800, 2950),
        },
        {
            "full_name": "screenpipe/screenpipe",
            "description": "24/7 local AI screen & mic recording with OCR and semantic search",
            "language": "Rust",
            "topics": ["rust", "ocr", "local-ai", "screen-recording"],
            "license_name": "MIT",
            "stars": 6400,
            "forks": 430,
            "stars_delta_24h": 145,
            "stars_delta_7d": 890,
            "surge_score": 0.81,
            "bucket": "creative_niche",
            "ai_summary": "全天候在本地静默录制屏幕和语音并做 OCR 索引，随时回溯你看过的一切内容。",
            "ai_highlight": "完全本地隐私运行，Rust 打造低功耗个人数字记忆库",
            "ai_category": "桌面 / 移动应用",
            "ai_tags": ["Rust", "本地记忆", "OCR", "隐私AI"],
            "ai_quality_score": 0.87,
            "sources": ["hackernews", "reddit_r_LocalLLaMA"],
            "star_history": _make_curve(45, 6400, 890),
        },
        {
            "full_name": "glanceapp/glance",
            "description": "A self-hosted dashboard that puts all your feeds in one place",
            "language": "Go",
            "topics": ["self-hosted", "dashboard", "rss", "minimal"],
            "license_name": "AGPL-3.0",
            "stars": 9200,
            "forks": 310,
            "stars_delta_24h": 98,
            "stars_delta_7d": 620,
            "surge_score": 0.77,
            "bucket": "creative_niche",
            "ai_summary": "极简高颜值个人主页仪表盘，一个页面聚合 RSS、GitHub 动态、天气与服务器状态。",
            "ai_highlight": "单二进制文件秒级部署，YAML 配置即可定制极客信息流看板",
            "ai_category": "开发效率",
            "ai_tags": ["Go", "Self-Hosted", "Dashboard", "RSS"],
            "ai_quality_score": 0.88,
            "sources": ["reddit_r_coolgithubprojects", "github_trending_weekly"],
            "star_history": _make_curve(60, 9200, 620),
        },
        {
            "full_name": "tinygrad/tinygrad",
            "description": "You like pytorch? You like micrograd? You love tinygrad!",
            "language": "Python",
            "topics": ["deep-learning", "gpu", "compiler", "pytorch"],
            "license_name": "MIT",
            "stars": 26900,
            "forks": 3020,
            "stars_delta_24h": 85,
            "stars_delta_7d": 540,
            "surge_score": 0.72,
            "bucket": "revival",
            "latest_release_tag": "v0.10.0",
            "ai_summary": "用极少核心代码实现完整深度学习框架与张量编译器，直接挑战主流重型框架。",
            "ai_highlight": "新版本大幅提速推理编译，极客学习底层算子与 GPU 调度的绝佳范本",
            "ai_category": "后端 / 基础设施",
            "ai_tags": ["深度学习", "编译器", "Python", "GPU"],
            "ai_quality_score": 0.90,
            "sources": ["github_search_revival", "hackernews"],
            "star_history": _make_curve(180, 26900, 540, flat_before=True),
        },
        {
            "full_name": "drawdb-io/drawdb",
            "description": "Free, simple, and intuitive online database diagram editor and SQL generator",
            "language": "JavaScript",
            "topics": ["database", "erd", "sql", "diagram"],
            "license_name": "MIT",
            "stars": 19500,
            "forks": 1410,
            "stars_delta_24h": 110,
            "stars_delta_7d": 760,
            "surge_score": 0.79,
            "bucket": "viral_hit",
            "homepage": "https://drawdb.app",
            "ai_summary": "免登录打开即用的数据库 ER 图设计器，拖拽建表并一键导出多种 SQL 脚本。",
            "ai_highlight": "界面清爽丝滑，支持导入现有 SQL 反向生成关系图",
            "ai_category": "Web / 前端",
            "ai_tags": ["数据库设计", "可视化", "SQL", "前端工具"],
            "ai_quality_score": 0.89,
            "sources": ["github_trending_weekly"],
            "star_history": _make_curve(90, 19500, 760),
        },
        {
            "full_name": "sst/opencode",
            "description": "AI coding agent, built for the terminal",
            "language": "Go",
            "topics": ["cli", "coding-agent", "terminal", "tui"],
            "license_name": "MIT",
            "stars": 1350,
            "forks": 92,
            "stars_delta_24h": 190,
            "stars_delta_7d": 1120,
            "surge_score": 0.91,
            "bucket": "early_gem",
            "ai_summary": "专为终端重度用户打造的开源 AI 编程助手，直接在命令行里多模型协作改代码。",
            "ai_highlight": "刚上线几天就冲上千星，TUI 交互精致且不绑定单一模型厂商",
            "ai_category": "AI / Agent",
            "ai_tags": ["终端", "AI编程", "Go", "TUI"],
            "ai_quality_score": 0.88,
            "sources": ["github_search_early_gem", "hackernews"],
            "star_history": _make_curve(12, 1350, 1120),
        },
        {
            "full_name": "chaitin/SafeLine",
            "description": "Self-hosted WAF with semantic analysis engine",
            "language": "Go",
            "topics": ["security", "waf", "self-hosted", "docker"],
            "license_name": "GPL-3.0",
            "stars": 13200,
            "forks": 790,
            "stars_delta_24h": 65,
            "stars_delta_7d": 410,
            "surge_score": 0.69,
            "bucket": "revival",
            "latest_release_tag": "v7.2.0",
            "ai_summary": "开箱即用的社区版 Web 应用防火墙，用智能语义分析挡住常见注入与 CC 攻击。",
            "ai_highlight": "一条 Docker 命令保护个人小站，后台流量拦截面板直观好看",
            "ai_category": "安全 / 网络",
            "ai_tags": ["WAF", "网络安全", "Docker", "Go"],
            "ai_quality_score": 0.84,
            "sources": ["github_search_revival"],
            "star_history": _make_curve(140, 13200, 410, flat_before=True),
        },
        {
            "full_name": "xyflow/xyflow",
            "description": "Powerful open source libraries for building node-based UIs with React or Svelte",
            "language": "TypeScript",
            "topics": ["react", "svelte", "node-editor", "workflow"],
            "license_name": "MIT",
            "stars": 25400,
            "forks": 1650,
            "stars_delta_24h": 72,
            "stars_delta_7d": 480,
            "surge_score": 0.71,
            "bucket": "viral_hit",
            "ai_summary": "做 AI 工作流画布、思维导图与节点编辑器的事实标准开源前端库（React Flow）。",
            "ai_highlight": "几乎所有可视化 Agent 编排界面背后都在用的高扩展画布引擎",
            "ai_category": "数据 / 可视化",
            "ai_tags": ["React", "TypeScript", "节点画布", "工作流"],
            "ai_quality_score": 0.91,
            "sources": ["github_trending_weekly"],
            "star_history": _make_curve(120, 25400, 480),
        },
        {
            "full_name": "charmbracelet/glow",
            "description": "Render markdown on the CLI, with pizzazz!",
            "language": "Go",
            "topics": ["markdown", "cli", "terminal", "tui"],
            "license_name": "MIT",
            "stars": 16100,
            "forks": 405,
            "stars_delta_24h": 54,
            "stars_delta_7d": 360,
            "surge_score": 0.68,
            "bucket": "creative_niche",
            "latest_release_tag": "v2.0.0",
            "ai_summary": "直接在终端里以高颜值排版阅读 Markdown 文档和 GitHub README，不用切浏览器。",
            "ai_highlight": "v2 大版本回归，终端美化教父 Charm 出品的极客阅读器",
            "ai_category": "开发效率",
            "ai_tags": ["CLI", "Markdown", "Go", "终端审美"],
            "ai_quality_score": 0.86,
            "sources": ["reddit_r_coolgithubprojects", "github_search_revival"],
            "star_history": _make_curve(160, 16100, 360, flat_before=True),
        },
        {
            "full_name": "nicholascelestin/term-2048-shader",
            "description": "Terminal raymarching & ASCII shader playground at 60fps",
            "language": "Rust",
            "topics": ["ascii", "shader", "terminal", "creative-coding"],
            "license_name": "MIT",
            "stars": 490,
            "forks": 24,
            "stars_delta_24h": 120,
            "stars_delta_7d": 450,
            "surge_score": 0.87,
            "bucket": "early_gem",
            "ai_summary": "把光线步进（Raymarching）3D 着色器塞进命令行，用彩色字符跑出 60 帧立体特效。",
            "ai_highlight": "纯粹又惊艳的极客脑洞玩具，一行 cargo run 感受终端里的 3D 魔法",
            "ai_category": "音视频 / 图形",
            "ai_tags": ["Rust", "Shader", "ASCII", "极客玩具"],
            "ai_quality_score": 0.83,
            "sources": ["reddit_r_SideProject", "hackernews"],
            "star_history": _make_curve(10, 490, 450),
        },
    ]

    inserted = 0
    for item in samples:
        full_name = item["full_name"]
        item["html_url"] = "https://github.com/" + full_name
        item["preview_images"] = [og_image_url(full_name)]
        item["is_demo"] = True
        item["is_filtered"] = False
        item["feature_vec"] = extract_repo_features(item)
        repo_id = db.upsert_repo(item)
        db.record_star_snapshot(repo_id, item["stars"])
        inserted += 1
    return inserted


class RefreshManager:
    """Coordinates manual background pool refresh and broadcasts SSE progress events."""

    def __init__(self, db: Database, client: HttpClient) -> None:
        self.db = db
        self.client = client
        self._lock = threading.Lock()
        self._running = False
        self._status: Dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "message": "就绪",
            "current": 0,
            "total": 0,
            "stats": {},
        }
        self._subscribers: List[queue.Queue] = []

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=64)
        with self._lock:
            self._subscribers.append(q)
            q.put(dict(self._status))
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _emit(
        self,
        stage: str,
        message: str,
        current: int = 0,
        total: int = 0,
        running: bool = True,
        stats: Optional[Dict[str, Any]] = None,
    ) -> None:
        payload = {
            "running": running,
            "stage": stage,
            "message": message,
            "current": current,
            "total": total,
            "stats": stats or {},
        }
        with self._lock:
            self._status = payload
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(dict(payload))
                except queue.Full:
                    dead.append(q)
            for d in dead:
                self._subscribers.remove(d)

    def start_refresh(self) -> Tuple[bool, str]:
        with self._lock:
            if self._running:
                return False, "正在刷新中，请稍候"
            self._running = True
        thread = threading.Thread(target=self._run_pipeline, daemon=True, name="tikhub-refresh")
        thread.start()
        return True, "刷新任务已启动"

    def _run_pipeline(self) -> None:
        try:
            settings = self.db.get_settings()
            self.client.set_proxy(settings.get("proxy_url", ""))
            github_token = (settings.get("github_token") or "").strip()

            self._emit("fetching_sources", "正在从 GitHub Trending / Search / HN / Reddit 聚合候选工程…")
            candidates, ch_counts = collect_all_candidates(self.client, github_token=github_token)

            if not candidates:
                self._emit(
                    "error",
                    "未拉取到候选仓库（请检查网络、代理或 GitHub API 限流）",
                    running=False,
                    stats={"channels": ch_counts},
                )
                return

            # Prioritize unseen & brand-new repos over already-seen/filtered ones so refresh quota yields fresh discoveries
            known = self.db.get_known_repo_states()
            seen_ids = self.db.get_seen_repo_ids()
            dismissed_ids = self.db.get_dismissed_repo_ids()

            def _cand_rank_key(c: Dict[str, Any]):
                return (
                    len(c.get("sources") or []),
                    int(c.get("stars_today") or 0) + int(c.get("stars_week") or 0),
                    int((c.get("source_meta") or {}).get("hn_score") or 0),
                )

            brand_new: List[Dict[str, Any]] = []
            unseen_existing: List[Dict[str, Any]] = []
            seen_existing: List[Dict[str, Any]] = []
            for c in candidates:
                info = known.get(c["full_name"].lower())
                if not info or info["is_demo"]:
                    brand_new.append(c)
                elif info["is_filtered"] or info["id"] in dismissed_ids:
                    continue
                elif info["id"] not in seen_ids:
                    unseen_existing.append(c)
                else:
                    seen_existing.append(c)

            brand_new.sort(key=_cand_rank_key, reverse=True)
            unseen_existing.sort(key=_cand_rank_key, reverse=True)
            seen_existing.sort(key=_cand_rank_key, reverse=True)

            # Cap per-refresh hydration budget to stay fast & polite to GitHub unauthenticated limits
            max_hydrate = 55 if github_token else 32
            batch = (brand_new + unseen_existing)[:max_hydrate]
            if len(batch) < max_hydrate:
                spare = min(5, max_hydrate - len(batch))
                batch.extend(seen_existing[:spare])
            total_batch = len(batch)

            self._emit(
                "hydrating_and_filtering",
                "已聚合 {0} 个候选，正在拉取详情、过滤噪音并提取演示图与飙升曲线…".format(len(candidates)),
                current=0,
                total=total_batch,
            )

            hydrated_list: List[Dict[str, Any]] = []
            filtered_count = 0
            completed = 0

            def _hydrate_one(cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
                existing = self.db.get_repo_by_name(cand["full_name"])
                snaps = self.db.get_star_snapshots(existing["id"]) if existing else []
                return hydrate_candidate(
                    client=self.client,
                    candidate=cand,
                    github_token=github_token,
                    existing_snapshots=snaps,
                )

            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(_hydrate_one, c) for c in batch]
                for fut in as_completed(futs):
                    completed += 1
                    try:
                        res = fut.result()
                        if res:
                            if res.get("is_filtered"):
                                filtered_count += 1
                                self.db.upsert_repo(res)
                            else:
                                hydrated_list.append(res)
                    except Exception:
                        pass
                    if completed % 4 == 0 or completed == total_batch:
                        self._emit(
                            "hydrating_and_filtering",
                            "正在拉取仓库详情与 Star 曲线（{0}/{1}）…".format(completed, total_batch),
                            current=completed,
                            total=total_batch,
                        )

            # Determine which repos still need AI analysis (re-analyze untranslated repos once API key is added)
            has_ai_key = bool((settings.get("llm_api_key") or "").strip())
            to_analyze: List[Dict[str, Any]] = []
            already_ready = 0
            for item in hydrated_list:
                existing = self.db.get_repo_by_name(item["full_name"])
                can_reuse = (
                    existing
                    and not existing.get("is_demo")
                    and existing.get("ai_summary")
                    and existing.get("ai_category")
                    and (existing.get("ai_translated") or not has_ai_key)
                )
                if can_reuse:
                    # Preserve existing AI analysis while updating fresh star/curve/image metrics
                    item["bucket"] = existing.get("bucket") or item.get("bucket") or "early_gem"
                    item["ai_summary"] = existing["ai_summary"]
                    item["ai_highlight"] = existing.get("ai_highlight") or ""
                    item["ai_category"] = existing["ai_category"]
                    item["ai_tags"] = existing.get("ai_tags") or []
                    item["ai_quality_score"] = existing.get("ai_quality_score") or 0.5
                    item["ai_translated"] = bool(existing.get("ai_translated"))
                    item["ai_readme_zh"] = existing.get("ai_readme_zh")
                    item["embedding"] = existing.get("embedding")
                    item["is_demo"] = False
                    item["feature_vec"] = extract_repo_features(item)
                    repo_id = self.db.upsert_repo(item)
                    self.db.record_star_snapshot(repo_id, item["stars"])
                    already_ready += 1
                else:
                    to_analyze.append(item)

            # Cap new AI calls at 32 per refresh; persist any overflow with heuristic analysis so nothing hydrated is wasted
            to_analyze.sort(key=lambda r: float(r.get("surge_score") or 0.0), reverse=True)
            analyze_batch = to_analyze[:32]
            overflow_batch = to_analyze[32:]
            ai_total = len(analyze_batch)
            ai_label = "AI 大白话总结与反水军质检" if has_ai_key else "本地智能分类与标签提取（未配置 AI Key）"

            self._emit(
                "ai_analyzing",
                "正在进行 {0}（0/{1}）…".format(ai_label, ai_total),
                current=0,
                total=ai_total,
            )

            newly_added = 0
            ai_filtered = 0

            def _analyze_one(repo_item: Dict[str, Any]) -> Dict[str, Any]:
                readme_excerpt = repo_item.pop("readme_excerpt", "")
                analysis = analyze_repo_with_ai(self.client, repo_item, readme_excerpt, settings)
                repo_item["bucket"] = analysis["bucket"]
                repo_item["ai_summary"] = analysis["summary"]
                repo_item["ai_highlight"] = analysis["highlight"]
                repo_item["ai_category"] = analysis["category"]
                repo_item["ai_tags"] = analysis["tags"]
                repo_item["ai_quality_score"] = analysis["quality_score"]
                repo_item["ai_translated"] = bool(analysis.get("ai_translated"))
                if analysis["is_noise"]:
                    repo_item["is_filtered"] = True
                    repo_item["filter_reason"] = analysis["noise_reason"] or "AI 判定为低质/水项目"
                else:
                    repo_item["is_filtered"] = False
                    emb_text = "{0}: {1}. {2}".format(
                        repo_item["full_name"],
                        repo_item.get("ai_summary") or repo_item.get("description") or "",
                        ", ".join(repo_item.get("ai_tags") or []),
                    )
                    repo_item["embedding"] = fetch_embedding(self.client, emb_text, settings)
                repo_item["is_demo"] = False
                repo_item["feature_vec"] = extract_repo_features(repo_item)
                return repo_item

            if ai_total > 0:
                ai_done = 0
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futs = [pool.submit(_analyze_one, item) for item in analyze_batch]
                    for fut in as_completed(futs):
                        ai_done += 1
                        try:
                            enriched = fut.result()
                            repo_id = self.db.upsert_repo(enriched)
                            if enriched.get("is_filtered"):
                                ai_filtered += 1
                            else:
                                self.db.record_star_snapshot(repo_id, enriched["stars"])
                                newly_added += 1
                        except Exception:
                            pass
                        self._emit(
                            "ai_analyzing",
                            "正在进行 {0}（{1}/{2}）…".format(ai_label, ai_done, ai_total),
                            current=ai_done,
                            total=ai_total,
                        )

            for extra_item in overflow_batch:
                try:
                    extra_item.pop("readme_excerpt", "")
                    h_res = heuristic_analyze_repo(extra_item)
                    extra_item["bucket"] = h_res["bucket"]
                    extra_item["ai_summary"] = h_res["summary"]
                    extra_item["ai_highlight"] = h_res["highlight"]
                    extra_item["ai_category"] = h_res["category"]
                    extra_item["ai_tags"] = h_res["tags"]
                    extra_item["ai_quality_score"] = h_res["quality_score"]
                    extra_item["ai_translated"] = False
                    extra_item["is_filtered"] = False
                    extra_item["is_demo"] = False
                    extra_item["feature_vec"] = extract_repo_features(extra_item)
                    repo_id = self.db.upsert_repo(extra_item)
                    self.db.record_star_snapshot(repo_id, extra_item["stars"])
                    newly_added += 1
                except Exception:
                    pass

            self.db.update_settings({"last_refresh_at": utc_now_iso()})
            prune_res = self.db.prune_storage(run_vacuum=True)
            counts = self.db.count_repos()
            summary_stats = {
                "channels": ch_counts,
                "candidates": len(candidates),
                "filtered_noise": filtered_count + ai_filtered,
                "newly_added": newly_added,
                "updated_existing": already_ready,
                "total_ready": counts["real_active"],
                "pruned": prune_res,
            }
            self._emit(
                "completed",
                "刷新完成！新增 {0} 个项目，更新 {1} 个，已过滤 {2} 个噪音仓库".format(
                    newly_added, already_ready, filtered_count + ai_filtered
                ),
                current=ai_total,
                total=ai_total,
                running=False,
                stats=summary_stats,
            )
        except Exception as exc:
            self._emit("error", "刷新过程出错：{0}".format(exc), running=False)
        finally:
            with self._lock:
                self._running = False
