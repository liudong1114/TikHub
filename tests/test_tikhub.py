"""Unit and integration tests for TikHub."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
import tempfile
import unittest

from tikhub.ai_client import heuristic_analyze_repo
from tikhub.db import Database
from tikhub.enrichment import (
    check_rule_noise,
    compute_surge_metrics,
    extract_readme_images,
)
from tikhub.pipeline import seed_demo_repos
from tikhub.recommender import (
    extract_repo_features,
    get_ranked_feed,
    record_interaction_and_update,
    sync_cold_start_from_github,
)
from tikhub.server import TikHubApp, make_handler
from tikhub.sources import extract_github_repo_from_url, parse_github_trending_html


class TestDatabaseAndNoiseFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_schema_wal_and_crud(self) -> None:
        with self.db.read_conn() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

        repo_id = self.db.upsert_repo(
            {
                "full_name": "acme/cool-cli",
                "description": "Fast terminal helper",
                "language": "Rust",
                "stars": 320,
                "forks": 18,
                "bucket": "early_gem",
                "ai_summary": "一个极快的终端效率工具。",
                "ai_category": "开发效率",
                "ai_tags": ["Rust", "CLI"],
                "surge_score": 0.85,
            }
        )
        self.assertGreater(repo_id, 0)
        self.db.record_star_snapshot(repo_id, 320)
        snaps = self.db.get_star_snapshots(repo_id)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["stars"], 320)

        fetched = self.db.get_repo_by_name("ACME/COOL-CLI")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["language"], "Rust")

    def test_noise_filter_rules(self) -> None:
        noisy_cases = [
            {"full_name": "sindresorhus/awesome-python", "description": "Curated list", "stars": 20000},
            {"full_name": "dev/backend-roadmap", "description": "Interview prep questions", "stars": 3000},
            {"full_name": "user/notes", "description": "前端八股文与面试题合集", "language": "Markdown", "stars": 900},
            {"full_name": "spam/empty-hype", "description": "Revolutionary AI", "language": "", "stars": 1200, "forks": 1, "repo_size": 4},
        ]
        for case in noisy_cases:
            is_noise, reason = check_rule_noise(case)
            self.assertTrue(is_noise, "Expected noise for {0}".format(case["full_name"]))
            self.assertTrue(bool(reason))

        valid_repo = {
            "full_name": "astral-sh/uv",
            "description": "An extremely fast Python package and project manager, written in Rust.",
            "language": "Rust",
            "topics": ["python", "package-manager"],
            "stars": 28000,
            "forks": 800,
            "repo_size": 12000,
        }
        is_noise, _ = check_rule_noise(valid_repo)
        self.assertFalse(is_noise)

    def test_storage_pruning_preserves_saved_and_profile(self) -> None:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        old_40d = (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old_20d = (now - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Old saved repo -> MUST survive pruning
        saved_id = self.db.upsert_repo(
            {
                "full_name": "keep/saved-gem",
                "stars": 900,
                "fetched_at": old_40d,
            }
        )
        self.db.save_repo(saved_id, category="开发效率")

        # 2. Expired unsaved active repo -> MUST be pruned
        self.db.upsert_repo(
            {
                "full_name": "old/unsaved-repo",
                "stars": 200,
                "fetched_at": old_40d,
            }
        )

        # 3. Expired filtered noise repo -> MUST be pruned
        self.db.upsert_repo(
            {
                "full_name": "old/awesome-noise",
                "stars": 5000,
                "is_filtered": True,
                "filter_reason": "noise",
                "fetched_at": old_20d,
            }
        )

        # 4. Recent unsaved repos exceeding max_unsaved_repos=2 -> oldest pruned
        recent_ids = []
        for idx in range(4):
            rid = self.db.upsert_repo(
                {
                    "full_name": "recent/repo-{0}".format(idx),
                    "stars": 100 + idx,
                    "fetched_at": (now - timedelta(hours=10 - idx)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            recent_ids.append(rid)

        # 5. Old transient interaction vs recent save interaction
        with self.db.write_conn() as conn:
            conn.execute(
                "INSERT INTO interactions(repo_id, event_type, watch_ms, meta_json, created_at) "
                "VALUES (?, 'dwell', 3000, '{}', ?)",
                (saved_id, old_40d),
            )
            conn.execute(
                "INSERT INTO interactions(repo_id, event_type, watch_ms, meta_json, created_at) "
                "VALUES (?, 'save', 0, '{}', ?)",
                (saved_id, old_40d),
            )

        # 6. 25 snapshots on saved_id -> trimmed to 20
        for s_idx in range(25):
            snap_ts = (now - timedelta(days=25 - s_idx)).strftime("%Y-%m-%dT12:00:00Z")
            self.db.record_star_snapshot(saved_id, 500 + s_idx * 10, captured_at=snap_ts)

        # 7. Over-sized profile weights -> compacted to max_profile_features=10
        big_weights = {"feat:{0}".format(i): float(i) * 0.01 for i in range(25)}
        big_weights["lang:rust"] = 3.5
        self.db.set_profile_value("sparse_weights", big_weights)

        res = self.db.prune_storage(
            max_unsaved_repos=2,
            repo_ttl_days=30,
            noise_ttl_days=14,
            interaction_ttl_days=30,
            max_snapshots_per_repo=20,
            max_profile_features=10,
            run_vacuum=True,
        )

        self.assertGreaterEqual(res["deleted_repos"], 4)
        self.assertEqual(res["deleted_interactions"], 1)
        self.assertEqual(res["deleted_snapshots"], 5)

        # Saved repo & profile survived
        self.assertIsNotNone(self.db.get_repo_by_id(saved_id))
        self.assertEqual(len(self.db.list_saved_repos()), 1)
        self.assertEqual(len(self.db.get_star_snapshots(saved_id)), 20)
        compacted_weights = self.db.get_profile_value("sparse_weights", {})
        self.assertEqual(len(compacted_weights), 10)
        self.assertIn("lang:rust", compacted_weights)

        # Expired repos removed; only 2 newest unsaved repos remain
        self.assertIsNone(self.db.get_repo_by_name("old/unsaved-repo"))
        self.assertIsNone(self.db.get_repo_by_name("old/awesome-noise"))
        self.assertIsNone(self.db.get_repo_by_name("recent/repo-0"))
        self.assertIsNone(self.db.get_repo_by_name("recent/repo-1"))
        self.assertIsNotNone(self.db.get_repo_by_name("recent/repo-2"))
        self.assertIsNotNone(self.db.get_repo_by_name("recent/repo-3"))


class TestSourcesAndEnrichment(unittest.TestCase):
    def test_github_url_extraction(self) -> None:
        self.assertEqual(extract_github_repo_from_url("https://github.com/browser-use/browser-use"), "browser-use/browser-use")
        self.assertEqual(extract_github_repo_from_url("See https://github.com/sst/opencode.git#readme"), "sst/opencode")
        self.assertIsNone(extract_github_repo_from_url("https://github.com/trending/python"))
        self.assertIsNone(extract_github_repo_from_url("https://example.com/foo/bar"))

    def test_trending_html_parsing(self) -> None:
        sample_html = """
        <article class="Box-row">
          <h2 class="h3 lh-condensed">
            <a href="/sst/opencode">sst / opencode</a>
          </h2>
          <p class="col-9 color-fg-muted my-1 pr-4">AI coding agent for terminal</p>
          <span class="d-inline-block float-sm-right">215 stars today</span>
        </article>
        """
        items = parse_github_trending_html(sample_html, since="daily")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["full_name"], "sst/opencode")
        self.assertEqual(items[0]["stars_today"], 215)

    def test_readme_image_extraction_and_badge_filtering(self) -> None:
        readme = """
        # Cool App
        ![build](https://img.shields.io/github/actions/workflow/status/a/b/ci.yml)
        [![Star History](https://api.star-history.com/svg?repos=a/b)](https://star-history.com)
        ![Screenshot](./docs/screenshot.png)
        <img src="assets/demo.gif" alt="Live Demo" />
        <img src="https://github.com/acme/app/blob/main/images/ui.jpg?raw=true" />
        """
        imgs = extract_readme_images(readme, "acme/app", default_branch="main", max_images=4)
        self.assertTrue(imgs[0].endswith("assets/demo.gif"))
        self.assertIn("https://raw.githubusercontent.com/acme/app/main/docs/screenshot.png", imgs)
        self.assertIn("https://raw.githubusercontent.com/acme/app/main/images/ui.jpg", imgs)
        self.assertFalse(any("shields.io" in u or "star-history" in u for u in imgs))

    def test_surge_metrics_computation(self) -> None:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        d14 = (now - timedelta(days=14)).strftime("%Y-%m-%d")
        d7_pt = (now - timedelta(days=7)).strftime("%Y-%m-%d")
        d0 = now.strftime("%Y-%m-%d")
        created = (now - timedelta(days=20)).strftime("%Y-%m-%dT00:00:00Z")

        history = [
            {"date": d14, "stars": 100},
            {"date": d7_pt, "stars": 180},
            {"date": d0, "stars": 920},
        ]
        d24, d7, score = compute_surge_metrics(
            total_stars=920,
            star_history=history,
            stars_today_hint=150,
            created_at=created,
            source_meta={"hn_score": 240},
        )
        self.assertGreaterEqual(d7, 680)
        self.assertEqual(d24, 150)
        self.assertGreater(score, 0.5)
        self.assertLessEqual(score, 1.0)


class TestRecommenderEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp_dir.name, "rec.db"))
        seed_demo_repos(self.db)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_real_time_learning_and_exploration(self) -> None:
        # Boost Rust + 音视频/图形 strongly, penalize Python AI Agent
        rust_repo = self.db.get_repo_by_name("nicholascelestin/term-2048-shader")
        py_repo = self.db.get_repo_by_name("browser-use/browser-use")
        self.assertIsNotNone(rust_repo)
        self.assertIsNotNone(py_repo)

        record_interaction_and_update(self.db, rust_repo["id"], "github_star")
        record_interaction_and_update(self.db, rust_repo["id"], "dwell", watch_ms=14000)
        record_interaction_and_update(self.db, py_repo["id"], "dismiss")

        # Another Rust repo should now get higher interest weights than before
        screenpipe = self.db.get_repo_by_name("screenpipe/screenpipe")
        self.assertIsNotNone(screenpipe)

        # Reset seen impressions so we can evaluate full ranking cleanly
        self.db.reset_seen_impressions()
        # Keep py_repo dismissed, verify it's excluded from feed
        cards, meta = get_ranked_feed(self.db, limit=10)
        self.assertTrue(meta["has_profile"])
        names = [c["full_name"] for c in cards]
        self.assertNotIn("browser-use/browser-use", names)
        self.assertTrue(len(cards) >= 5)
        # Slot index 4 (5th item) is dedicated to exploration
        self.assertTrue(cards[4]["is_explore"])
        self.assertTrue(all(bool(c.get("reason_tag")) for c in cards))

    def test_cold_start_mocked_client(self) -> None:
        class _FakeResp:
            status = 200

            def json(self):
                return [
                    {"language": "Rust", "topics": ["cli", "terminal"], "description": "Fast Rust CLI"},
                    {"language": "Rust", "topics": ["tui"], "description": "Terminal UI framework"},
                    {"language": "Go", "topics": ["server"], "description": "Fast Go HTTP router"},
                ]

        class _FakeClient:
            def github_get_json(self, url, token="", timeout=15.0):
                return _FakeResp()

        ok, msg, summary = sync_cold_start_from_github(self.db, _FakeClient(), "testuser")
        self.assertTrue(ok)
        self.assertIn("testuser", msg)
        self.assertEqual(summary["starred_sampled"], 3)
        self.assertEqual(summary["top_languages"][0], "Rust")

    def test_seen_repos_never_silently_reappear(self) -> None:
        self.db.reset_seen_impressions()
        cards, meta = get_ranked_feed(self.db, limit=10)
        self.assertEqual(len(cards), 10)
        self.assertFalse(meta["pool_exhausted"])

        # Immediate 0ms impression permanently marks a repo as seen
        first_id = cards[0]["id"]
        saved_id = cards[1]["id"]
        dismissed_id = cards[2]["id"]
        record_interaction_and_update(self.db, first_id, "impression", watch_ms=0)
        self.db.save_repo(saved_id)
        record_interaction_and_update(self.db, dismissed_id, "dismiss")

        cards_next, _ = get_ranked_feed(self.db, limit=10)
        next_ids = {c["id"] for c in cards_next}
        self.assertNotIn(first_id, next_ids)
        self.assertNotIn(saved_id, next_ids)
        self.assertNotIn(dismissed_id, next_ids)

        # Mark all remaining repos seen and confirm pool reports exhausted without silent recycling
        for c in cards[3:]:
            record_interaction_and_update(self.db, c["id"], "impression", watch_ms=0)
        cards_empty, meta_empty = get_ranked_feed(self.db, limit=10)
        self.assertEqual(cards_empty, [])
        self.assertTrue(meta_empty["pool_exhausted"])
        self.assertEqual(meta_empty["unseen_remaining"], 0)

        # Resetting seen impressions restores only non-saved, non-dismissed repos
        self.db.reset_seen_impressions()
        cards_reset, _ = get_ranked_feed(self.db, limit=10)
        reset_ids = {c["id"] for c in cards_reset}
        self.assertEqual(len(reset_ids), 8)
        self.assertIn(first_id, reset_ids)
        self.assertNotIn(saved_id, reset_ids)
        self.assertNotIn(dismissed_id, reset_ids)

    def test_heuristic_ai_fallback(self) -> None:
        res = heuristic_analyze_repo(
            {
                "full_name": "acme/mcp-agent",
                "description": "Local MCP agent runner for coding",
                "language": "Python",
                "topics": ["mcp", "agent"],
                "stars": 420,
                "stars_delta_7d": 210,
                "surge_score": 0.78,
            }
        )
        self.assertFalse(res["is_noise"])
        self.assertEqual(res["category"], "AI / Agent")
        self.assertIn(res["bucket"], ("early_gem", "viral_hit", "creative_niche", "revival"))


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class TestHttpServerIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self.tmp_dir.name, "srv.db")
        static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static"))
        self.app = TikHubApp(db_path=db_path, static_dir=static_dir)
        self.handler_cls = make_handler(self.app)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _req(self, path: str, method: str = "GET", payload=None):
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else b""
        lines = [
            "{0} {1} HTTP/1.1".format(method, path),
            "Host: 127.0.0.1:8765",
            "Connection: close",
        ]
        if payload is not None:
            lines.append("Content-Type: application/json")
            lines.append("Content-Length: {0}".format(len(body_bytes)))
        raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body_bytes

        sock = _FakeSocket(raw_req)
        self.handler_cls(sock, ("127.0.0.1", 50000), None)
        raw_resp = sock._wfile.getvalue()

        head_raw, _, resp_body = raw_resp.partition(b"\r\n\r\n")
        head_lines = head_raw.decode("utf-8", errors="replace").split("\r\n")
        status_code = int(head_lines[0].split(" ", 2)[1])
        headers = {}
        for h in head_lines[1:]:
            if ":" in h:
                k, v = h.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        text = resp_body.decode("utf-8", errors="replace")
        if "application/json" in headers.get("content-type", ""):
            return status_code, json.loads(text)
        return status_code, text

    def test_end_to_end_api_and_static(self) -> None:
        # Static SPA assets
        status, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("TikHub", html)

        status, css = self._req("/css/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("--bg-canvas", css)

        status, js = self._req("/js/app.js")
        self.assertEqual(status, 200)
        self.assertIn("FeedController", js)

        status, prompt_js = self._req("/js/prompt.js")
        self.assertEqual(status, 200)
        self.assertIn("buildAiInstallPrompt", prompt_js)

        # Health & Settings
        status, health = self._req("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, _ = self._req(
            "/api/settings",
            method="POST",
            payload={"github_username": "octocat", "llm_model": "deepseek-chat", "auto_translate": False},
        )
        self.assertEqual(status, 200)
        _, settings = self._req("/api/settings")
        self.assertEqual(settings["github_username"], "octocat")
        self.assertFalse(settings["auto_translate"])
        self.assertIn("storage", settings)
        self.assertIn("db_size_human", settings["storage"])

        # Seed demo & fetch feed
        _, seeded = self._req("/api/demo-seed", method="POST", payload={})
        self.assertEqual(seeded["seeded"], 10)

        _, feed = self._req("/api/feed?limit=5")
        self.assertEqual(len(feed["items"]), 5)
        first_id = feed["items"][0]["id"]

        # Save & dwell interactions
        _, save_res = self._req(
            "/api/interact",
            method="POST",
            payload={"repo_id": first_id, "event_type": "save"},
        )
        self.assertTrue(save_res["ok"])

        _, saved_list = self._req("/api/saved")
        self.assertEqual(saved_list["total"], 1)
        self.assertEqual(saved_list["items"][0]["id"], first_id)

        # Delete saved & reset seen
        _, del_res = self._req("/api/saved/{0}".format(first_id), method="DELETE")
        self.assertTrue(del_res["ok"])

        _, saved_after = self._req("/api/saved")
        self.assertEqual(saved_after["total"], 0)

        _, reset_res = self._req("/api/feed/reset-seen", method="POST", payload={})
        self.assertTrue(reset_res["ok"])

        _, prune_res = self._req("/api/storage/prune", method="POST", payload={})
        self.assertTrue(prune_res["ok"])
        self.assertIn("storage", prune_res)

        # Translation endpoints: missing API key guard & cached translation readback
        st_missing, res_missing = self._req(
            "/api/repos/{0}/translate".format(first_id),
            method="POST",
            payload={},
        )
        self.assertEqual(st_missing, 400)
        self.assertEqual(res_missing["code"], "missing_api_key")

        st_batch_missing, batch_missing = self._req(
            "/api/translate/batch",
            method="POST",
            payload={},
        )
        self.assertEqual(st_batch_missing, 400)
        self.assertEqual(batch_missing["code"], "missing_api_key")

        # Save cached translation directly and verify /translate returns cached immediately
        self.app.db.update_repo_translation(
            repo_id=first_id,
            summary="缓存的中文一句话总结",
            highlight="核心亮点",
            readme_zh={"summary": "缓存的中文一句话总结", "overview": "完整中文解读"},
        )
        st_cached, res_cached = self._req(
            "/api/repos/{0}/translate".format(first_id),
            method="POST",
            payload={},
        )
        self.assertEqual(st_cached, 200)
        self.assertTrue(res_cached["cached"])
        self.assertEqual(res_cached["translation"]["overview"], "完整中文解读")

        # Lightweight translate-summary cached hit vs skipped
        st_sum_cached, res_sum_cached = self._req(
            "/api/repos/{0}/translate-summary".format(first_id),
            method="POST",
            payload={},
        )
        self.assertEqual(st_sum_cached, 200)
        self.assertTrue(res_sum_cached["cached"])

        other_id = feed["items"][1]["id"]
        st_sum_skip, res_sum_skip = self._req(
            "/api/repos/{0}/translate-summary".format(other_id),
            method="POST",
            payload={},
        )
        self.assertEqual(st_sum_skip, 200)
        self.assertTrue(res_sum_skip.get("skipped"))

        # Channel filter endpoint
        _, ch_feed = self._req("/api/feed?limit=10&channel=early_gem")
        self.assertTrue(len(ch_feed["items"]) >= 1)
        self.assertTrue(all(it["bucket"] == "early_gem" for it in ch_feed["items"]))

    def test_translation_migration_and_deepseek_client(self) -> None:
        from tikhub.ai_client import translate_repo_with_deepseek

        # Untranslated active non-demo repo tracking
        rid = self.app.db.upsert_repo(
            {
                "full_name": "acme/english-only-tool",
                "description": "A blazingly fast terminal multiplexer",
                "language": "Rust",
                "stars": 640,
                "ai_summary": "A blazingly fast terminal multiplexer",
                "ai_category": "开发效率",
                "ai_translated": False,
                "is_demo": False,
            }
        )
        untranslated = self.app.db.get_untranslated_repos(limit=10)
        self.assertEqual([r["id"] for r in untranslated], [rid])

        # Missing key guard
        ok, msg, extra = translate_repo_with_deepseek(
            client=None,
            repo={"full_name": "acme/english-only-tool"},
            readme_text="# English Tool",
            settings={"llm_api_key": ""},
        )
        self.assertFalse(ok)
        self.assertEqual(extra.get("code"), "missing_api_key")

        # Mocked DeepSeek Chat Completions response
        class _FakeTxResp:
            status = 200

            def json(self):
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "极速现代终端复用器，轻松分屏管理多个会话。",
                                        "highlight": "Rust 打造零延迟响应，开箱自带优雅状态栏",
                                        "overview": "解决传统终端分屏配置繁琐的痛点，适合日常开发与远程服务器管理。",
                                        "features": ["极低内存占用", "内置多标签与分屏", "支持插件扩展"],
                                        "quickstart": "cargo install english-only-tool",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                }

        class _FakeTxClient:
            def post_json(self, url, payload, headers=None, timeout=30.0):
                self.called_url = url
                self.called_model = payload["model"]
                return _FakeTxResp()

        fake_client = _FakeTxClient()
        ok2, _, tx = translate_repo_with_deepseek(
            client=fake_client,
            repo={"full_name": "acme/english-only-tool", "description": "Fast tmux"},
            readme_text="# Install\ncargo install english-only-tool",
            settings={
                "llm_api_key": "sk-test",
                "llm_base_url": "https://api.deepseek.com/v1",
                "llm_model": "deepseek-chat",
            },
        )
        self.assertTrue(ok2)
        self.assertEqual(fake_client.called_url, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(fake_client.called_model, "deepseek-chat")
        self.assertEqual(len(tx["features"]), 3)

        updated = self.app.db.update_repo_translation(
            repo_id=rid,
            summary=tx["summary"],
            highlight=tx["highlight"],
            readme_zh=tx,
        )
        self.assertTrue(updated["ai_translated"])
        self.assertEqual(updated["ai_readme_zh"]["quickstart"], "cargo install english-only-tool")
        self.assertEqual(self.app.db.get_untranslated_repos(limit=10), [])

    def test_app_cli_args_for_desktop_shell(self) -> None:
        from app import parse_args

        args = parse_args([
            "--host", "127.0.0.1",
            "--port", "0",
            "--no-open",
            "--ready-marker",
            "--db-path", "/tmp/custom.db",
        ])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 0)
        self.assertTrue(args.no_open)
        self.assertTrue(args.ready_marker)
        self.assertEqual(args.db_path, "/tmp/custom.db")


class TestIntentSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self.tmp_dir.name, "search.db")
        static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static"))
        self.app = TikHubApp(db_path=db_path, static_dir=static_dir)
        self.handler_cls = make_handler(self.app)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _req(self, path: str, method: str = "GET", payload=None):
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else b""
        lines = [
            "{0} {1} HTTP/1.1".format(method, path),
            "Host: 127.0.0.1:8765",
            "Connection: close",
        ]
        if payload is not None:
            lines.append("Content-Type: application/json")
            lines.append("Content-Length: {0}".format(len(body_bytes)))
        raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body_bytes
        sock = _FakeSocket(raw_req)
        self.handler_cls(sock, ("127.0.0.1", 50000), None)
        head_raw, _, resp_body = sock._wfile.getvalue().partition(b"\r\n\r\n")
        status_code = int(head_raw.decode("utf-8", errors="replace").split("\r\n")[0].split(" ", 2)[1])
        return status_code, json.loads(resp_body.decode("utf-8", errors="replace"))

    def test_heuristic_query_planner_and_quality_metrics(self) -> None:
        from tikhub.search import compute_repo_quality_metrics, heuristic_plan_search_queries

        plan = heuristic_plan_search_queries("本地 PDF 转 Markdown Python 工具")
        self.assertEqual(plan["language_hint"], "Python")
        self.assertTrue(plan["optimized_prompt"])
        self.assertTrue(plan["suggested_refinements"])
        self.assertTrue(any("pdf" in q.lower() and "markdown" in q.lower() for q in plan["queries"]))

        # Fuzzy / misspelled English query still recovers relevant candidate
        typo_plan = heuristic_plan_search_queries("markdwon pdf")
        self.assertIn("markdown", typo_plan["keywords"])

        # Short Chinese generative intent maps cleanly
        img_plan = heuristic_plan_search_queries("生图")
        self.assertIn("image", img_plan["keywords"])

        now_iso = datetime.now(timezone.utc).isoformat()
        good_repo = {
            "full_name": "acme/pdf2md",
            "description": "Fast local PDF to Markdown converter with layout preservation",
            "language": "Python",
            "topics": ["pdf", "markdown", "ocr"],
            "license_name": "MIT",
            "homepage": "https://example.com",
            "stars": 4200,
            "forks": 310,
            "repo_size": 1200,
            "pushed_at": now_iso,
        }
        stale_repo = {
            "full_name": "old/tool",
            "description": "misc",
            "language": "",
            "topics": [],
            "license_name": "",
            "homepage": "",
            "stars": 15,
            "forks": 0,
            "repo_size": 10,
            "pushed_at": "2019-01-01T00:00:00Z",
        }
        m_good = compute_repo_quality_metrics(good_repo, plan["keywords"])
        m_stale = compute_repo_quality_metrics(stale_repo, plan["keywords"])
        self.assertGreater(m_good["prelim_score"], m_stale["prelim_score"])
        self.assertGreaterEqual(m_good["activity"], 95)
        self.assertGreaterEqual(m_good["engineering"], 90)

    def test_post_api_search_with_ai_and_fallback(self) -> None:
        from tikhub.http_client import HttpResponse

        now_iso = datetime.now(timezone.utc).isoformat()

        def _fake_request(method: str, url: str, headers=None, data=None, timeout=None):
            if "api.github.com/search/repositories" in url:
                payload = {
                    "items": [
                        {
                            "full_name": "acme/awesome-pdf",
                            "html_url": "https://github.com/acme/awesome-pdf",
                            "description": "Curated list of awesome PDF resources",
                            "language": "Markdown",
                            "topics": ["awesome", "pdf"],
                            "stargazers_count": 9000,
                            "forks_count": 800,
                            "size": 50,
                            "pushed_at": now_iso,
                        },
                        {
                            "full_name": "acme/pdf-craft",
                            "html_url": "https://github.com/acme/pdf-craft",
                            "homepage": "https://pdfcraft.example.com",
                            "description": "Convert scanned PDF books into clean Markdown locally",
                            "language": "Python",
                            "topics": ["pdf", "markdown", "ocr"],
                            "license": {"spdx_id": "MIT"},
                            "stargazers_count": 3200,
                            "forks_count": 240,
                            "size": 1400,
                            "pushed_at": now_iso,
                        },
                        {
                            "full_name": "acme/mini-pdf-notes",
                            "html_url": "https://github.com/acme/mini-pdf-notes",
                            "description": "Extract highlights from PDF to markdown",
                            "language": "Python",
                            "topics": ["pdf", "markdown"],
                            "license": {"spdx_id": "Apache-2.0"},
                            "stargazers_count": 280,
                            "forks_count": 22,
                            "size": 320,
                            "pushed_at": now_iso,
                        },
                    ]
                }
                return HttpResponse(status=200, headers={}, body=json.dumps(payload).encode("utf-8"))

            body_obj = json.loads((data or b"{}").decode("utf-8"))
            sys_msg = body_obj["messages"][0]["content"]
            if "优化专家" in sys_msg or "检索专家" in sys_msg:
                content = json.dumps(
                    {
                        "optimized_prompt": "寻找可在本地将扫描 PDF 高精度转换为 Markdown 的 Python 开源工具",
                        "intent_summary": "本地把 PDF 转换为 Markdown",
                        "queries": ["pdf to markdown python", "scanned pdf markdown ocr", "pdf markdown"],
                        "keywords": ["pdf", "markdown", "ocr"],
                        "language_hint": "Python",
                        "suggested_refinements": ["支持批量转换", "带桌面界面", "纯 CLI 轻量"],
                    },
                    ensure_ascii=False,
                )
            else:
                content = json.dumps(
                    {
                        "results": [
                            {
                                "index": 0,
                                "relevance": 95,
                                "summary_zh": "本地将扫描版 PDF 高精度转成 Markdown。",
                                "match_reason": "专为本地 PDF 转 Markdown 设计，带 OCR 与版面识别",
                                "fit_tag": "最贴合",
                            },
                            {
                                "index": 1,
                                "relevance": 72,
                                "summary_zh": "从 PDF 提取标注并导出为 Markdown。",
                                "match_reason": "轻量工具，适合笔记导出场景",
                                "fit_tag": "轻量易用",
                            },
                        ]
                    },
                    ensure_ascii=False,
                )
            resp_payload = {"choices": [{"message": {"content": content}}]}
            return HttpResponse(status=200, headers={}, body=json.dumps(resp_payload, ensure_ascii=False).encode("utf-8"))

        # Keep real HttpClient instance so github_get_json & post_json are exercised end-to-end
        self.app.http_client.request = _fake_request
        # Empty query rejected
        st_bad, _ = self._req("/api/search", method="POST", payload={"query": "  "})
        self.assertEqual(st_bad, 400)

        # AI-assisted search
        self.app.db.update_settings({"llm_api_key": "sk-test-key", "llm_model": "deepseek-chat"})
        st, res = self._req("/api/search", method="POST", payload={"query": "想找个能把pdf搞成笔记格式的"})
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertTrue(res["ai_used"])
        self.assertIn("optimized_prompt", res["search_plan"])
        self.assertEqual(len(res["search_plan"]["suggested_refinements"]), 3)
        names = [it["full_name"] for it in res["items"]]
        self.assertNotIn("acme/awesome-pdf", names)
        self.assertEqual(names[0], "acme/pdf-craft")
        self.assertGreaterEqual(res["items"][0]["quality_score"], res["items"][1]["quality_score"])
        self.assertTrue(res["items"][0]["id"] > 0)

        # Saved interaction works directly on search result id (with damped search profile weight)
        st_save, save_res = self._req(
            "/api/interact",
            method="POST",
            payload={"repo_id": res["items"][0]["id"], "event_type": "save", "meta": {"source": "search"}},
        )
        self.assertEqual(st_save, 200)
        self.assertTrue(save_res["ok"])
        self.assertAlmostEqual(save_res["delta"], 0.105, places=3)

        # Search-only repos must NOT pollute Discovery Feed or real_active count
        _, health_after_search = self._req("/api/health")
        self.assertEqual(health_after_search["counts"]["real_active"], 0)
        _, feed_after_search = self._req("/api/feed?limit=15")
        feed_names = [r["full_name"] for r in feed_after_search["items"]]
        self.assertNotIn("acme/pdf-craft", feed_names)
        self.assertNotIn("acme/mini-pdf-notes", feed_names)

        # Search-saved repo stays in saved_repos, and /api/profile/reset preserves saved repos while clearing weights
        self.assertTrue(self.app.db.get_profile_value("sparse_weights"))
        st_rst, rst_res = self._req("/api/profile/reset", method="POST", payload={})
        self.assertEqual(st_rst, 200)
        self.assertTrue(rst_res["ok"])
        self.assertIsNone(self.app.db.get_profile_value("sparse_weights", None))
        _, saved_res = self._req("/api/saved")
        self.assertEqual(len(saved_res["items"]), 1)
        self.assertEqual(saved_res["items"][0]["full_name"], "acme/pdf-craft")

        # Fallback without LLM key still works even with typo/fuzzy input
        self.app.db.update_settings({"llm_api_key": ""})
        st_fb, res_fb = self._req("/api/search", method="POST", payload={"query": "markdwon pdf"})
        self.assertEqual(st_fb, 200)
        self.assertFalse(res_fb["ai_used"])
        self.assertEqual(len(res_fb["items"]), 2)
        self.assertTrue(res_fb["search_plan"]["optimized_prompt"])

    def test_get_repo_detail_extracts_readme_images_and_excerpt(self) -> None:
        from tikhub.http_client import HttpResponse

        rid = self.app.db.upsert_repo(
            {
                "full_name": "acme/demo-app",
                "description": "Visual desktop app",
                "language": "Swift",
                "stars": 1200,
                "forks": 80,
                "default_branch": "main",
                "preview_images": ["https://opengraph.githubassets.com/1/acme/demo-app"],
            }
        )

        readme_md = (
            "# Demo App\n\n"
            "![badge](https://img.shields.io/badge/license-MIT-blue.svg)\n"
            "![screenshot](https://raw.githubusercontent.com/acme/demo-app/main/assets/demo.gif)\n\n"
            "A clean native macOS app for organizing local PDFs and markdown notes effortlessly.\n"
        )

        def _fake_detail_req(method: str, url: str, headers=None, data=None, timeout=None):
            if "raw.githubusercontent.com" in url:
                return HttpResponse(status=200, headers={}, body=readme_md.encode("utf-8"))
            return HttpResponse(status=404, headers={}, body=b"")

        self.app.http_client.request = _fake_detail_req
        st, detail = self._req("/api/repos/{0}/detail".format(rid))
        self.assertEqual(st, 200)
        self.assertTrue(detail["ok"])
        self.assertIn("https://raw.githubusercontent.com/acme/demo-app/main/assets/demo.gif", detail["repo"]["preview_images"])
        self.assertIn("clean native macOS app", detail["readme_excerpt"])
        # Persisted back to SQLite as well
        saved_repo = self.app.db.get_repo_by_id(rid)
        self.assertIn("demo.gif", saved_repo["preview_images"][0])

    def test_audit_fixes_rate_buckets_case_dedup_search_preserve_and_symmetric_unsave(self) -> None:
        from tikhub.http_client import HttpClient, HttpResponse
        from tikhub.search import search_repos_by_intent

        # 1. Separate Core vs Search GitHub rate-limit buckets
        client = HttpClient()
        client._update_github_limits(
            "https://api.github.com/repos/foo/bar",
            {"x-ratelimit-remaining": "55", "x-ratelimit-reset": "1000"},
        )
        client._update_github_limits(
            "https://api.github.com/search/repositories?q=test",
            {"x-ratelimit-remaining": "3", "x-ratelimit-reset": "2000"},
        )
        self.assertEqual(client.github_core_remaining, 55)
        self.assertEqual(client.github_rate_remaining, 55)
        self.assertEqual(client.github_search_remaining, 3)

        # 2. Case-insensitive upsert_repo updates existing row instead of duplicating
        id1 = self.app.db.upsert_repo(
            {
                "full_name": "chaitin/SafeLine",
                "stars": 13000,
                "stars_delta_24h": 88,
                "stars_delta_7d": 510,
                "latest_release_tag": "v7.2.0",
                "sources": ["github_trending_daily"],
            }
        )
        id2 = self.app.db.upsert_repo(
            {
                "full_name": "Chaitin/safeline",
                "stars": 13050,
                "sources": ["hackernews"],
            }
        )
        self.assertEqual(id1, id2)
        self.assertEqual(len(self.app.db.get_known_repo_states()), 1)

        # 3. Search on existing feed repo preserves surge deltas & release tag
        def _fake_waf_search(method: str, url: str, headers=None, data=None, timeout=None):
            if "api.github.com/search/repositories" in url:
                payload = {
                    "items": [
                        {
                            "full_name": "chaitin/SafeLine",
                            "html_url": "https://github.com/chaitin/SafeLine",
                            "description": "Self-hosted WAF",
                            "language": "Go",
                            "topics": ["waf", "security"],
                            "stargazers_count": 13100,
                            "forks_count": 800,
                            "size": 900,
                            "pushed_at": datetime.now(timezone.utc).isoformat(),
                        }
                    ]
                }
                return HttpResponse(status=200, headers={}, body=json.dumps(payload).encode("utf-8"))
            return HttpResponse(status=404, headers={}, body=b"")

        client.request = _fake_waf_search
        search_repos_by_intent(self.app.db, client, "waf", settings={})
        preserved = self.app.db.get_repo_by_id(id1)
        self.assertEqual(preserved["stars_delta_24h"], 88)
        self.assertEqual(preserved["stars_delta_7d"], 510)
        self.assertEqual(preserved["latest_release_tag"], "v7.2.0")

        # 4. Save (+0.35) + Unsave (-0.35) cancels cleanly to 0
        record_interaction_and_update(self.app.db, id1, "save")
        record_interaction_and_update(self.app.db, id1, "unsave")
        weights = self.app.db.get_profile_value("sparse_weights", {})
        self.assertTrue(all(abs(v) < 1e-4 for v in weights.values()))


if __name__ == "__main__":
    unittest.main()
