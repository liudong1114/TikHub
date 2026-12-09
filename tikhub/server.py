"""HTTP API & static SPA server built on Python stdlib ThreadingHTTPServer."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import queue
import re
import urllib.parse
from typing import Any, Dict, Optional, Set, Tuple

from tikhub.ai_client import (
    analyze_repo_with_ai,
    test_ai_connection,
    translate_repo_with_deepseek,
)
from tikhub.db import Database
from tikhub.enrichment import extract_readme_images, fetch_readme_raw
from tikhub.http_client import HttpClient
from tikhub.pipeline import RefreshManager, seed_demo_repos
from tikhub.recommender import (
    get_ranked_feed,
    record_interaction_and_update,
    sync_cold_start_from_github,
)
from tikhub.search import search_repos_by_intent


class TikHubApp:
    """Application container shared across request handler threads."""

    def __init__(self, db_path: str, static_dir: str) -> None:
        self.db = Database(db_path)
        settings = self.db.get_settings()
        self.http_client = HttpClient(proxy_url=settings.get("proxy_url", ""))
        self.refresh_manager = RefreshManager(self.db, self.http_client)
        self.static_dir = os.path.abspath(static_dir)


def _mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return s[:4] + "..." + s[-4:]


def _clean_readme_excerpt(raw_md: str, max_len: int = 700) -> str:
    """Strip markdown image/badge lines and HTML tags into a compact readable excerpt."""
    if not raw_md:
        return ""
    lines: List[str] = []
    for line in raw_md.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(("![", "[![", "<img", "<a ", "<p ", "</p", "<div", "</div", "---", "===")):
            continue
        cleaned = re.sub(r"<[^>]+>", " ", s)
        cleaned = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", cleaned)
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) >= 4:
            lines.append(cleaned)
        if sum(len(x) + 1 for x in lines) >= max_len + 120:
            break
    joined = "\n".join(lines).strip()
    if len(joined) > max_len:
        joined = joined[:max_len].rstrip() + "…"
    return joined


def make_handler(app: TikHubApp) -> type:
    """Create a BaseHTTPRequestHandler subclass bound to the given TikHubApp."""

    class TikHubHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep terminal output quiet and readable
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Dict[str, Any]:
            length_hdr = self.headers.get("Content-Length") or "0"
            try:
                length = int(length_hdr)
            except ValueError:
                return {}
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 2 * 1024 * 1024))
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _serve_static(self, req_path: str) -> None:
            rel = req_path.lstrip("/") or "index.html"
            if ".." in rel.split("/"):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            target = os.path.abspath(os.path.join(app.static_dir, rel))
            if not target.startswith(app.static_dir):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            if os.path.isdir(target):
                target = os.path.join(target, "index.html")
            if not os.path.isfile(target):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return

            ctype, _ = mimetypes.guess_type(target)
            if target.endswith(".js"):
                ctype = "application/javascript; charset=utf-8"
            elif target.endswith(".css"):
                ctype = "text/css; charset=utf-8"
            elif target.endswith(".html"):
                ctype = "text/html; charset=utf-8"
            elif target.endswith(".svg"):
                ctype = "image/svg+xml"
            elif not ctype:
                ctype = "application/octet-stream"

            with open(target, "rb") as fh:
                data = fh.read()

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _handle_sse_refresh(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            sub_q = app.refresh_manager.subscribe()
            try:
                while True:
                    try:
                        event = sub_q.get(timeout=15.0)
                        msg = "data: {0}\n\n".format(json.dumps(event, ensure_ascii=False))
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                        if not event.get("running") and event.get("stage") in ("completed", "error"):
                            break
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                app.refresh_manager.unsubscribe(sub_q)

        # --------------------------------------------------------------
        # HTTP Methods
        # --------------------------------------------------------------

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health":
                counts = app.db.count_repos()
                settings = app.db.get_settings()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "counts": counts,
                        "storage": app.db.get_storage_stats(),
                        "refresh": app.refresh_manager.status(),
                        "has_llm_key": bool((settings.get("llm_api_key") or "").strip()),
                        "auto_translate": settings.get("auto_translate", "true") == "true",
                        "has_github_token": bool((settings.get("github_token") or "").strip()),
                        "github_username": settings.get("github_username", ""),
                        "last_refresh_at": settings.get("last_refresh_at", ""),
                    },
                )
                return

            if path == "/api/settings":
                s = app.db.get_settings()
                cold_summary = app.db.get_profile_value("cold_start_summary", None)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "llm_base_url": s["llm_base_url"],
                        "llm_model": s["llm_model"],
                        "embedding_model": s["embedding_model"],
                        "has_llm_api_key": bool(s["llm_api_key"]),
                        "llm_api_key_masked": _mask_secret(s["llm_api_key"]),
                        "github_username": s["github_username"],
                        "has_github_token": bool(s["github_token"]),
                        "github_token_masked": _mask_secret(s["github_token"]),
                        "auto_github_star": s["auto_github_star"] == "true",
                        "auto_translate": s.get("auto_translate", "true") == "true",
                        "proxy_url": s["proxy_url"],
                        "last_refresh_at": s["last_refresh_at"],
                        "last_cold_start_at": s["last_cold_start_at"],
                        "cold_start_summary": cold_summary,
                        "storage": app.db.get_storage_stats(),
                    },
                )
                return

            if path == "/api/refresh/status":
                self._send_json(HTTPStatus.OK, app.refresh_manager.status())
                return

            if path == "/api/refresh/stream":
                self._handle_sse_refresh()
                return

            if path == "/api/feed":
                try:
                    limit = max(1, min(50, int((qs.get("limit") or ["15"])[0])))
                except ValueError:
                    limit = 15
                raw_exc = (qs.get("exclude_ids") or [""])[0]
                exclude_ids: Set[int] = set()
                for part in raw_exc.split(","):
                    part = part.strip()
                    if part.isdigit():
                        exclude_ids.add(int(part))

                channel = (qs.get("channel") or ["all"])[0]
                cards, meta = get_ranked_feed(
                    app.db, limit=limit, exclude_ids=exclude_ids, channel=channel
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "items": cards,
                        "meta": meta,
                        "counts": app.db.count_repos(),
                    },
                )
                return

            if path == "/api/saved":
                category = (qs.get("category") or [""])[0]
                query = (qs.get("q") or [""])[0]
                items = app.db.list_saved_repos(category=category, query=query)
                categories = app.db.get_saved_categories()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "items": items,
                        "categories": categories,
                        "total": sum(c["count"] for c in categories),
                    },
                )
                return

            m_detail = re.match(r"^/api/repos/(\d+)/detail$", path)
            if m_detail:
                repo_id = int(m_detail.group(1))
                repo = app.db.get_repo_by_id(repo_id)
                if not repo:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "repo_not_found"})
                    return
                settings = app.db.get_settings()
                app.http_client.set_proxy(settings.get("proxy_url", ""))
                readme_text = fetch_readme_raw(
                    app.http_client,
                    repo["full_name"],
                    default_branch=repo.get("default_branch") or "main",
                )
                existing_imgs = repo.get("preview_images") or []
                only_og = not existing_imgs or all("opengraph.githubassets.com" in u for u in existing_imgs)
                if only_og and readme_text:
                    imgs = extract_readme_images(
                        readme_text,
                        repo["full_name"],
                        default_branch=repo.get("default_branch") or "main",
                    )
                    if imgs:
                        updated = app.db.update_repo_preview_images(repo_id, imgs)
                        if updated:
                            repo = updated
                clean_repo = dict(repo)
                clean_repo.pop("feature_vec", None)
                clean_repo.pop("embedding", None)
                clean_repo["is_saved"] = repo_id in app.db.get_saved_repo_ids()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "repo": clean_repo,
                        "readme_excerpt": _clean_readme_excerpt(readme_text),
                    },
                )
                return

            if path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown_endpoint"})
                return

            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_json_body()

            if path == "/api/settings":
                updates: Dict[str, Any] = {}
                for k in (
                    "llm_base_url",
                    "llm_model",
                    "embedding_model",
                    "github_username",
                    "auto_github_star",
                    "auto_translate",
                    "proxy_url",
                ):
                    if k in body:
                        updates[k] = body[k]
                # Only overwrite secrets if non-empty (or explicit clear flag passed)
                if body.get("clear_llm_api_key"):
                    updates["llm_api_key"] = ""
                elif body.get("llm_api_key"):
                    updates["llm_api_key"] = body["llm_api_key"]

                if body.get("clear_github_token"):
                    updates["github_token"] = ""
                elif body.get("github_token"):
                    updates["github_token"] = body["github_token"]

                saved = app.db.update_settings(updates)
                app.http_client.set_proxy(saved.get("proxy_url", ""))
                self._send_json(HTTPStatus.OK, {"ok": True, "message": "设置已保存"})
                return

            if path == "/api/settings/test-ai":
                current = app.db.get_settings()
                temp = dict(current)
                for k in ("llm_base_url", "llm_model", "proxy_url"):
                    if k in body and body[k]:
                        temp[k] = str(body[k]).strip()
                if body.get("llm_api_key"):
                    temp["llm_api_key"] = str(body["llm_api_key"]).strip()
                app.http_client.set_proxy(temp.get("proxy_url", ""))
                ok, msg = test_ai_connection(app.http_client, temp)
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "message": msg})
                return

            if path == "/api/cold-start":
                settings = app.db.get_settings()
                username = str(body.get("github_username") or settings.get("github_username") or "").strip()
                token = str(body.get("github_token") or settings.get("github_token") or "").strip()
                if body.get("proxy_url"):
                    app.http_client.set_proxy(str(body["proxy_url"]))
                ok, msg, summary = sync_cold_start_from_github(app.db, app.http_client, username, token)
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    {"ok": ok, "message": msg, "summary": summary},
                )
                return

            if path == "/api/refresh":
                started, msg = app.refresh_manager.start_refresh()
                code = HTTPStatus.ACCEPTED if started else HTTPStatus.CONFLICT
                self._send_json(code, {"ok": started, "message": msg, "status": app.refresh_manager.status()})
                return

            if path == "/api/demo-seed":
                count = seed_demo_repos(app.db)
                self._send_json(HTTPStatus.OK, {"ok": True, "seeded": count})
                return

            if path == "/api/feed/reset-seen":
                cleared = app.db.reset_seen_impressions()
                self._send_json(HTTPStatus.OK, {"ok": True, "cleared": cleared})
                return

            if path == "/api/profile/reset":
                app.db.reset_user_profile()
                self._send_json(HTTPStatus.OK, {"ok": True, "message": "已重置兴趣画像"})
                return

            if path == "/api/storage/prune":
                res = app.db.prune_storage(
                    max_unsaved_repos=200,
                    repo_ttl_days=14,
                    noise_ttl_days=0,
                    dismissed_ttl_days=30,
                    interaction_ttl_days=7,
                    run_vacuum=True,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "pruned": res, "storage": res["storage"]},
                )
                return

            if path == "/api/translate/batch":
                settings = app.db.get_settings()
                if not (settings.get("llm_api_key") or "").strip():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "ok": False,
                            "code": "missing_api_key",
                            "message": "请先在设置中填写 DeepSeek API Key",
                        },
                    )
                    return

                app.http_client.set_proxy(settings.get("proxy_url", ""))
                targets = app.db.get_untranslated_repos(limit=15)
                translated_count = 0

                def _tx_one(r: Dict[str, Any]) -> bool:
                    readme = fetch_readme_raw(
                        app.http_client,
                        r["full_name"],
                        default_branch=r.get("default_branch") or "main",
                    )
                    analysis = analyze_repo_with_ai(app.http_client, r, readme[:2400], settings)
                    if not analysis.get("ai_translated"):
                        return False
                    app.db.update_repo_translation(
                        repo_id=r["id"],
                        summary=analysis["summary"],
                        highlight=analysis["highlight"],
                        category=analysis["category"],
                        tags=analysis["tags"],
                    )
                    return True

                if targets:
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        futs = [pool.submit(_tx_one, item) for item in targets]
                        for fut in as_completed(futs):
                            try:
                                if fut.result():
                                    translated_count += 1
                            except Exception:
                                pass

                remaining = len(app.db.get_untranslated_repos(limit=100))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "translated": translated_count,
                        "remaining": remaining,
                        "message": "已用 DeepSeek 翻译 {0} 个项目".format(translated_count),
                    },
                )
                return

            m_tx = re.match(r"^/api/repos/(\d+)/translate$", path)
            if m_tx:
                repo_id = int(m_tx.group(1))
                repo = app.db.get_repo_by_id(repo_id)
                if not repo:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "repo_not_found"})
                    return

                force = bool(body.get("force"))
                cached_zh = repo.get("ai_readme_zh")
                if isinstance(cached_zh, dict) and cached_zh and not force:
                    clean_repo = dict(repo)
                    clean_repo.pop("feature_vec", None)
                    clean_repo.pop("embedding", None)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "cached": True,
                            "repo": clean_repo,
                            "translation": cached_zh,
                        },
                    )
                    return

                settings = app.db.get_settings()
                if not (settings.get("llm_api_key") or "").strip():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "ok": False,
                            "code": "missing_api_key",
                            "message": "请先在设置中填写 DeepSeek API Key",
                        },
                    )
                    return

                app.http_client.set_proxy(settings.get("proxy_url", ""))
                readme_text = fetch_readme_raw(
                    app.http_client,
                    repo["full_name"],
                    default_branch=repo.get("default_branch") or "main",
                )
                ok, msg, tx_data = translate_repo_with_deepseek(
                    app.http_client, repo, readme_text, settings
                )
                if not ok:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "message": msg, "code": tx_data.get("code", "")},
                    )
                    return

                updated = app.db.update_repo_translation(
                    repo_id=repo_id,
                    summary=tx_data.get("summary", ""),
                    highlight=tx_data.get("highlight", ""),
                    readme_zh=tx_data,
                )
                clean_updated = dict(updated or repo)
                clean_updated.pop("feature_vec", None)
                clean_updated.pop("embedding", None)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "cached": False,
                        "repo": clean_updated,
                        "translation": tx_data,
                    },
                )
                return

            m_tx_sum = re.match(r"^/api/repos/(\d+)/translate-summary$", path)
            if m_tx_sum:
                repo_id = int(m_tx_sum.group(1))
                repo = app.db.get_repo_by_id(repo_id)
                if not repo:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "repo_not_found"})
                    return

                if repo.get("ai_translated"):
                    clean_repo = dict(repo)
                    clean_repo.pop("feature_vec", None)
                    clean_repo.pop("embedding", None)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "cached": True, "repo": clean_repo},
                    )
                    return

                settings = app.db.get_settings()
                if (
                    settings.get("auto_translate", "true") != "true"
                    or not (settings.get("llm_api_key") or "").strip()
                ):
                    self._send_json(HTTPStatus.OK, {"ok": False, "skipped": True})
                    return

                app.http_client.set_proxy(settings.get("proxy_url", ""))
                readme = fetch_readme_raw(
                    app.http_client,
                    repo["full_name"],
                    default_branch=repo.get("default_branch") or "main",
                )
                analysis = analyze_repo_with_ai(app.http_client, repo, readme[:2400], settings)
                if not analysis.get("ai_translated"):
                    self._send_json(HTTPStatus.OK, {"ok": False, "skipped": True})
                    return

                updated = app.db.update_repo_translation(
                    repo_id=repo_id,
                    summary=analysis["summary"],
                    highlight=analysis["highlight"],
                    category=analysis["category"],
                    tags=analysis["tags"],
                )
                clean_updated = dict(updated or repo)
                clean_updated.pop("feature_vec", None)
                clean_updated.pop("embedding", None)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "cached": False, "repo": clean_updated},
                )
                return

            if path == "/api/search":
                query_text = str(body.get("query") or "").strip()
                if not query_text:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "message": "请输入你想找的项目或需求描述"},
                    )
                    return
                sort_mode = str(body.get("sort") or "quality").strip()
                settings = app.db.get_settings()
                app.http_client.set_proxy(settings.get("proxy_url", ""))
                result = search_repos_by_intent(
                    app.db,
                    app.http_client,
                    query=query_text[:300],
                    settings=settings,
                    sort=sort_mode,
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/interact":
                repo_id = body.get("repo_id")
                event_type = str(body.get("event_type") or "").strip()
                watch_ms = int(body.get("watch_ms") or 0)
                if not repo_id or not event_type:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "repo_id and event_type required"})
                    return
                repo_id = int(repo_id)
                repo = app.db.get_repo_by_id(repo_id)
                if not repo:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "repo_not_found"})
                    return

                res = record_interaction_and_update(
                    app.db,
                    repo_id=repo_id,
                    event_type=event_type,
                    watch_ms=watch_ms,
                    meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                )

                settings = app.db.get_settings()
                token = (settings.get("github_token") or "").strip()
                auto_star = settings.get("auto_github_star") == "true"

                gh_starred_now: Optional[bool] = None
                gh_star_error = ""

                def _try_github_star() -> Tuple[bool, str]:
                    if not token:
                        return False, "未配置 GitHub Token"
                    url = "https://api.github.com/user/starred/{0}".format(repo["full_name"])
                    resp = app.http_client.github_put_empty(url, token=token)
                    if resp.status in (204, 200):
                        return True, ""
                    return False, "GitHub Star 同步失败（HTTP {0}）".format(resp.status)

                if event_type == "save":
                    if auto_star and token:
                        ok_star, err = _try_github_star()
                        gh_starred_now = ok_star
                        gh_star_error = err
                    app.db.save_repo(
                        repo_id=repo_id,
                        category=repo.get("ai_category") or "",
                        note=str(body.get("note") or ""),
                        github_starred=gh_starred_now,
                    )
                elif event_type == "unsave":
                    app.db.unsave_repo(repo_id)
                elif event_type == "github_star":
                    ok_star, err = _try_github_star()
                    gh_starred_now = ok_star
                    gh_star_error = err
                    if ok_star:
                        app.db.save_repo(
                            repo_id=repo_id,
                            category=repo.get("ai_category") or "",
                            github_starred=True,
                        )

                res["github_starred"] = gh_starred_now
                if gh_star_error:
                    res["github_star_error"] = gh_star_error
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown_endpoint"})

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/saved/"):
                tail = path[len("/api/saved/"):].strip("/")
                if tail.isdigit():
                    app.db.unsave_repo(int(tail))
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown_endpoint"})

    return TikHubHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8765,
    db_path: str = "data/tikhub.db",
    static_dir: str = "static",
) -> Tuple[ThreadingHTTPServer, TikHubApp]:
    """Instantiate TikHubApp and ThreadingHTTPServer."""
    app = TikHubApp(db_path=db_path, static_dir=static_dir)
    handler_cls = make_handler(app)
    server = ThreadingHTTPServer((host, port), handler_cls)
    server.daemon_threads = True
    return server, app
