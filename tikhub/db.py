"""SQLite storage layer for TikHub."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import threading
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set


DEFAULT_SETTINGS: Dict[str, str] = {
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    "embedding_model": "",
    "github_username": "",
    "github_token": "",
    "auto_github_star": "false",
    "auto_translate": "true",
    "proxy_url": "",
    "last_refresh_at": "",
    "last_cold_start_at": "",
}

_JSON_FIELDS = {
    "topics_json": ("topics", []),
    "star_history_json": ("star_history", []),
    "preview_images_json": ("preview_images", []),
    "sources_json": ("sources", []),
    "ai_tags_json": ("ai_tags", []),
    "ai_readme_zh_json": ("ai_readme_zh", None),
    "feature_vec_json": ("feature_vec", {}),
    "embedding_json": ("embedding", None),
}


def utc_now_iso() -> str:
    """Return current UTC time in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _row_to_repo(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    for col_name, (clean_name, default_val) in _JSON_FIELDS.items():
        raw = data.pop(col_name, None)
        if isinstance(default_val, list):
            fallback: Any = list(default_val)
        elif isinstance(default_val, dict):
            fallback = dict(default_val)
        else:
            fallback = default_val
        data[clean_name] = _json_loads(raw, fallback)
    data["is_filtered"] = bool(data.get("is_filtered", 0))
    data["is_demo"] = bool(data.get("is_demo", 0))
    data["ai_translated"] = bool(data.get("ai_translated", 0))
    return data


class Database:
    """Thread-safe SQLite database wrapper using WAL mode."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._write_lock = threading.RLock()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_conn(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        with self.write_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS repos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL UNIQUE,
                    html_url TEXT NOT NULL DEFAULT '',
                    homepage TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    topics_json TEXT NOT NULL DEFAULT '[]',
                    license_name TEXT NOT NULL DEFAULT '',
                    stars INTEGER NOT NULL DEFAULT 0,
                    forks INTEGER NOT NULL DEFAULT 0,
                    open_issues INTEGER NOT NULL DEFAULT 0,
                    repo_size INTEGER NOT NULL DEFAULT 0,
                    default_branch TEXT NOT NULL DEFAULT 'main',
                    created_at TEXT NOT NULL DEFAULT '',
                    pushed_at TEXT NOT NULL DEFAULT '',
                    latest_release_at TEXT NOT NULL DEFAULT '',
                    latest_release_tag TEXT NOT NULL DEFAULT '',
                    stars_delta_24h INTEGER NOT NULL DEFAULT 0,
                    stars_delta_7d INTEGER NOT NULL DEFAULT 0,
                    surge_score REAL NOT NULL DEFAULT 0.0,
                    star_history_json TEXT NOT NULL DEFAULT '[]',
                    preview_images_json TEXT NOT NULL DEFAULT '[]',
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    bucket TEXT NOT NULL DEFAULT 'early_gem',
                    ai_summary TEXT NOT NULL DEFAULT '',
                    ai_highlight TEXT NOT NULL DEFAULT '',
                    ai_category TEXT NOT NULL DEFAULT '',
                    ai_tags_json TEXT NOT NULL DEFAULT '[]',
                    ai_quality_score REAL NOT NULL DEFAULT 0.5,
                    ai_translated INTEGER NOT NULL DEFAULT 0,
                    ai_readme_zh_json TEXT NOT NULL DEFAULT '',
                    is_filtered INTEGER NOT NULL DEFAULT 0,
                    filter_reason TEXT NOT NULL DEFAULT '',
                    feature_vec_json TEXT NOT NULL DEFAULT '{}',
                    embedding_json TEXT,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    enriched_at TEXT NOT NULL DEFAULT '',
                    fetched_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_repos_active
                    ON repos (is_filtered, is_demo, surge_score DESC);
                CREATE INDEX IF NOT EXISTS idx_repos_bucket
                    ON repos (bucket);

                CREATE TABLE IF NOT EXISTS star_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo_id INTEGER NOT NULL,
                    stars INTEGER NOT NULL,
                    captured_at TEXT NOT NULL,
                    FOREIGN KEY (repo_id) REFERENCES repos(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_star_snapshots_repo
                    ON star_snapshots (repo_id, captured_at);

                CREATE TABLE IF NOT EXISTS interactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    watch_ms INTEGER NOT NULL DEFAULT 0,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (repo_id) REFERENCES repos(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_interactions_repo_event
                    ON interactions (repo_id, event_type);
                CREATE INDEX IF NOT EXISTS idx_interactions_created
                    ON interactions (created_at DESC);

                CREATE TABLE IF NOT EXISTS saved_repos (
                    repo_id INTEGER PRIMARY KEY,
                    category TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    github_starred INTEGER NOT NULL DEFAULT 0,
                    saved_at TEXT NOT NULL,
                    FOREIGN KEY (repo_id) REFERENCES repos(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_profile (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
                """
            )
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, v),
                )
            # Safe schema migration for existing SQLite databases
            existing_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(repos)").fetchall()
            }
            if "ai_translated" not in existing_cols:
                conn.execute("ALTER TABLE repos ADD COLUMN ai_translated INTEGER NOT NULL DEFAULT 0")
            if "ai_readme_zh_json" not in existing_cols:
                conn.execute("ALTER TABLE repos ADD COLUMN ai_readme_zh_json TEXT NOT NULL DEFAULT ''")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_settings(self) -> Dict[str, str]:
        with self.read_conn() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        for row in rows:
            merged[row["key"]] = row["value"]
        return merged

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, str]:
        with self.write_conn() as conn:
            for key, val in updates.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if isinstance(val, bool):
                    str_val = "true" if val else "false"
                elif val is None:
                    str_val = ""
                else:
                    str_val = str(val).strip()
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str_val),
                )
        return self.get_settings()

    # ------------------------------------------------------------------
    # Repos & Star Snapshots
    # ------------------------------------------------------------------

    def upsert_repo(self, repo: Dict[str, Any]) -> int:
        full_name = str(repo["full_name"]).strip()
        now = utc_now_iso()

        existing = self.get_repo_by_name(full_name)
        canonical_full_name = existing["full_name"] if existing else full_name
        merged_sources: List[str] = list(repo.get("sources") or [])
        if existing:
            prev_sources = existing.get("sources") or []
            seen_src = set(merged_sources)
            for src in prev_sources:
                if src not in seen_src:
                    merged_sources.append(src)
                    seen_src.add(src)

        existing_readme_zh = existing.get("ai_readme_zh") if existing else None
        existing_translated = bool(existing.get("ai_translated")) if existing else False
        eff_readme_zh = repo.get("ai_readme_zh") if repo.get("ai_readme_zh") is not None else existing_readme_zh
        eff_translated = bool(repo.get("ai_translated")) if "ai_translated" in repo else existing_translated

        fields: Dict[str, Any] = {
            "full_name": canonical_full_name,
            "html_url": repo.get("html_url") or ("https://github.com/" + full_name),
            "homepage": repo.get("homepage") or "",
            "description": repo.get("description") or "",
            "language": repo.get("language") or "",
            "topics_json": _json_dumps(repo.get("topics") or []),
            "license_name": repo.get("license_name") or "",
            "stars": int(repo.get("stars") or 0),
            "forks": int(repo.get("forks") or 0),
            "open_issues": int(repo.get("open_issues") or 0),
            "repo_size": int(repo.get("repo_size") or 0),
            "default_branch": repo.get("default_branch") or "main",
            "created_at": repo.get("created_at") or "",
            "pushed_at": repo.get("pushed_at") or "",
            "latest_release_at": (
                repo.get("latest_release_at")
                if "latest_release_at" in repo
                else (existing.get("latest_release_at") if existing else "")
            ) or "",
            "latest_release_tag": (
                repo.get("latest_release_tag")
                if "latest_release_tag" in repo
                else (existing.get("latest_release_tag") if existing else "")
            ) or "",
            "stars_delta_24h": int(
                (repo.get("stars_delta_24h") if "stars_delta_24h" in repo else (existing.get("stars_delta_24h") if existing else 0)) or 0
            ),
            "stars_delta_7d": int(
                (repo.get("stars_delta_7d") if "stars_delta_7d" in repo else (existing.get("stars_delta_7d") if existing else 0)) or 0
            ),
            "surge_score": float(repo.get("surge_score") or 0.0),
            "star_history_json": _json_dumps(repo.get("star_history") or []),
            "preview_images_json": _json_dumps(repo.get("preview_images") or []),
            "sources_json": _json_dumps(merged_sources),
            "bucket": repo.get("bucket") or "early_gem",
            "ai_summary": repo.get("ai_summary") or "",
            "ai_highlight": repo.get("ai_highlight") or "",
            "ai_category": repo.get("ai_category") or "",
            "ai_tags_json": _json_dumps(repo.get("ai_tags") or []),
            "ai_quality_score": float(
                repo.get("ai_quality_score") if repo.get("ai_quality_score") is not None else 0.5
            ),
            "ai_translated": 1 if eff_translated else 0,
            "ai_readme_zh_json": _json_dumps(eff_readme_zh) if eff_readme_zh is not None else "",
            "is_filtered": 1 if repo.get("is_filtered") else 0,
            "filter_reason": repo.get("filter_reason") or "",
            "feature_vec_json": _json_dumps(repo.get("feature_vec") or {}),
            "embedding_json": _json_dumps(repo["embedding"]) if repo.get("embedding") is not None else None,
            "is_demo": 1 if repo.get("is_demo") else 0,
            "enriched_at": repo.get("enriched_at") or now,
            "fetched_at": repo.get("fetched_at") or now,
        }

        columns = list(fields.keys())
        placeholders = ", ".join(["?"] * len(columns))
        update_clause = ", ".join(
            "{0} = excluded.{0}".format(col) for col in columns if col != "full_name"
        )

        with self.write_conn() as conn:
            conn.execute(
                "INSERT INTO repos ({cols}) VALUES ({vals}) "
                "ON CONFLICT(full_name) DO UPDATE SET {upd}".format(
                    cols=", ".join(columns),
                    vals=placeholders,
                    upd=update_clause,
                ),
                [fields[col] for col in columns],
            )
            row = conn.execute(
                "SELECT id FROM repos WHERE LOWER(full_name) = LOWER(?)",
                (full_name,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id FROM repos WHERE full_name = ?",
                    (full_name,),
                ).fetchone()
            return int(row["id"])

    def get_repo_by_id(self, repo_id: int) -> Optional[Dict[str, Any]]:
        with self.read_conn() as conn:
            row = conn.execute("SELECT * FROM repos WHERE id = ?", (repo_id,)).fetchone()
        return _row_to_repo(row) if row else None

    def get_repo_by_name(self, full_name: str) -> Optional[Dict[str, Any]]:
        with self.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM repos WHERE LOWER(full_name) = LOWER(?)",
                (full_name.strip(),),
            ).fetchone()
        return _row_to_repo(row) if row else None

    def get_known_repo_states(self) -> Dict[str, Dict[str, Any]]:
        """Return lightweight lookup map keyed by lowercased full_name."""
        with self.read_conn() as conn:
            rows = conn.execute("SELECT id, full_name, is_filtered, is_demo FROM repos").fetchall()
        return {
            str(r["full_name"]).lower(): {
                "id": int(r["id"]),
                "is_filtered": bool(r["is_filtered"]),
                "is_demo": bool(r["is_demo"]),
            }
            for r in rows
        }

    def get_active_repos(self, include_demo: bool = True) -> List[Dict[str, Any]]:
        query = "SELECT * FROM repos WHERE is_filtered = 0"
        if not include_demo:
            query += " AND is_demo = 0"
        query += " ORDER BY surge_score DESC, id DESC"
        with self.read_conn() as conn:
            rows = conn.execute(query).fetchall()
        return [_row_to_repo(r) for r in rows]

    def delete_demo_repos(self) -> int:
        with self.write_conn() as conn:
            cur = conn.execute("DELETE FROM repos WHERE is_demo = 1")
            return cur.rowcount

    def update_repo_translation(
        self,
        repo_id: int,
        summary: str = "",
        highlight: str = "",
        readme_zh: Optional[Dict[str, Any]] = None,
        category: str = "",
        tags: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist DeepSeek Chinese summary / README digest for a repo."""
        sets: List[str] = ["ai_translated = 1"]
        params: List[Any] = []
        if summary:
            sets.append("ai_summary = ?")
            params.append(summary.strip())
        if highlight:
            sets.append("ai_highlight = ?")
            params.append(highlight.strip())
        if readme_zh is not None:
            sets.append("ai_readme_zh_json = ?")
            params.append(_json_dumps(readme_zh))
        if category:
            sets.append("ai_category = ?")
            params.append(category.strip())
        if tags:
            sets.append("ai_tags_json = ?")
            params.append(_json_dumps(tags))
        params.append(int(repo_id))

        with self.write_conn() as conn:
            conn.execute(
                "UPDATE repos SET {0} WHERE id = ?".format(", ".join(sets)),
                params,
            )
        return self.get_repo_by_id(repo_id)

    def update_repo_preview_images(
        self,
        repo_id: int,
        preview_images: List[str],
    ) -> Optional[Dict[str, Any]]:
        """Persist extracted README preview image URLs for a repo."""
        with self.write_conn() as conn:
            conn.execute(
                "UPDATE repos SET preview_images_json = ? WHERE id = ?",
                (_json_dumps(preview_images), int(repo_id)),
            )
        return self.get_repo_by_id(repo_id)

    def get_untranslated_repos(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Return active non-demo feed repos that have not yet been AI-translated."""
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM repos WHERE is_filtered = 0 AND is_demo = 0 AND ai_translated = 0 "
                "AND COALESCE(sources_json, '[]') != '[\"intent_search\"]' "
                "ORDER BY surge_score DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [_row_to_repo(r) for r in rows]

    def count_repos(self) -> Dict[str, int]:
        with self.read_conn() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN is_filtered = 0 AND is_demo = 0 AND COALESCE(sources_json, '[]') != '["intent_search"]' THEN 1 ELSE 0 END) AS real_active,
                    SUM(CASE WHEN is_filtered = 0 AND is_demo = 1 THEN 1 ELSE 0 END) AS demo_active,
                    SUM(CASE WHEN is_filtered = 1 THEN 1 ELSE 0 END) AS filtered
                FROM repos
                """
            ).fetchone()
            saved_row = conn.execute("SELECT COUNT(*) AS saved FROM saved_repos").fetchone()
        return {
            "total": int(row["total"] or 0),
            "real_active": int(row["real_active"] or 0),
            "demo_active": int(row["demo_active"] or 0),
            "filtered": int(row["filtered"] or 0),
            "saved": int(saved_row["saved"] or 0),
        }

    def record_star_snapshot(self, repo_id: int, stars: int, captured_at: Optional[str] = None) -> None:
        ts = captured_at or utc_now_iso()
        with self.write_conn() as conn:
            last = conn.execute(
                "SELECT stars, captured_at FROM star_snapshots "
                "WHERE repo_id = ? ORDER BY captured_at DESC, id DESC LIMIT 1",
                (repo_id,),
            ).fetchone()
            # Avoid noisy duplicate snapshot within the same hour if stars unchanged
            if last and int(last["stars"]) == int(stars) and str(last["captured_at"])[:13] == ts[:13]:
                return
            conn.execute(
                "INSERT INTO star_snapshots(repo_id, stars, captured_at) VALUES (?, ?, ?)",
                (repo_id, int(stars), ts),
            )

    def get_star_snapshots(self, repo_id: int) -> List[Dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT stars, captured_at FROM star_snapshots "
                "WHERE repo_id = ? ORDER BY captured_at ASC, id ASC",
                (repo_id,),
            ).fetchall()
        return [{"stars": int(r["stars"]), "captured_at": r["captured_at"]} for r in rows]

    # ------------------------------------------------------------------
    # Interactions & Saved Repos
    # ------------------------------------------------------------------

    def log_interaction(
        self,
        repo_id: int,
        event_type: str,
        watch_ms: int = 0,
        meta: Optional[Dict[str, Any]] = None,
    ) -> int:
        now = utc_now_iso()
        with self.write_conn() as conn:
            cur = conn.execute(
                "INSERT INTO interactions(repo_id, event_type, watch_ms, meta_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (repo_id, event_type, int(watch_ms), _json_dumps(meta or {}), now),
            )
            return int(cur.lastrowid)

    def get_dismissed_repo_ids(self) -> Set[int]:
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT repo_id FROM interactions WHERE event_type = 'dismiss'"
            ).fetchall()
        return {int(r["repo_id"]) for r in rows}

    def get_seen_repo_ids(self) -> Set[int]:
        with self.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT repo_id FROM interactions
                WHERE event_type IN (
                    'impression', 'dwell', 'quick_skip', 'dismiss',
                    'save', 'github_star', 'open_repo', 'open_demo'
                )
                UNION
                SELECT repo_id FROM saved_repos
                """
            ).fetchall()
        return {int(r["repo_id"]) for r in rows}

    def reset_seen_impressions(self) -> int:
        with self.write_conn() as conn:
            cur = conn.execute(
                "DELETE FROM interactions WHERE event_type IN "
                "('impression', 'dwell', 'quick_skip', 'open_repo', 'open_demo')"
            )
            return cur.rowcount

    def save_repo(
        self,
        repo_id: int,
        category: str = "",
        note: str = "",
        github_starred: Optional[bool] = None,
    ) -> None:
        now = utc_now_iso()
        with self.write_conn() as conn:
            existing = conn.execute(
                "SELECT github_starred, category, note FROM saved_repos WHERE repo_id = ?",
                (repo_id,),
            ).fetchone()
            final_cat = category or (existing["category"] if existing else "")
            final_note = note or (existing["note"] if existing else "")
            if github_starred is None:
                final_starred = int(existing["github_starred"]) if existing else 0
            else:
                final_starred = 1 if github_starred else 0
            conn.execute(
                "INSERT INTO saved_repos(repo_id, category, note, github_starred, saved_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(repo_id) DO UPDATE SET "
                "category = excluded.category, "
                "note = excluded.note, "
                "github_starred = excluded.github_starred",
                (repo_id, final_cat, final_note, final_starred, now),
            )

    def unsave_repo(self, repo_id: int) -> None:
        with self.write_conn() as conn:
            conn.execute("DELETE FROM saved_repos WHERE repo_id = ?", (repo_id,))

    def get_saved_repo_ids(self) -> Set[int]:
        with self.read_conn() as conn:
            rows = conn.execute("SELECT repo_id FROM saved_repos").fetchall()
        return {int(r["repo_id"]) for r in rows}

    def list_saved_repos(self, category: str = "", query: str = "") -> List[Dict[str, Any]]:
        sql = (
            "SELECT r.*, s.category AS saved_category, s.note AS saved_note, "
            "s.github_starred AS github_starred, s.saved_at AS saved_at "
            "FROM saved_repos s JOIN repos r ON r.id = s.repo_id "
            "WHERE 1=1"
        )
        params: List[Any] = []
        if category and category != "全部":
            sql += " AND (s.category = ? OR r.ai_category = ?)"
            params.extend([category, category])
        if query:
            like = "%" + query.strip() + "%"
            sql += (
                " AND (r.full_name LIKE ? OR r.description LIKE ? "
                "OR r.ai_summary LIKE ? OR r.ai_tags_json LIKE ? OR r.language LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        sql += " ORDER BY s.saved_at DESC"
        with self.read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        results: List[Dict[str, Any]] = []
        for row in rows:
            item = _row_to_repo(row)
            item["saved_category"] = row["saved_category"] or item.get("ai_category") or "未分类"
            item["saved_note"] = row["saved_note"] or ""
            item["github_starred"] = bool(row["github_starred"])
            item["saved_at"] = row["saved_at"]
            item["is_saved"] = True
            results.append(item)
        return results

    def get_saved_categories(self) -> List[Dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT
                    COALESCE(NULLIF(s.category, ''), NULLIF(r.ai_category, ''), '未分类') AS cat,
                    COUNT(*) AS cnt
                FROM saved_repos s
                JOIN repos r ON r.id = s.repo_id
                GROUP BY cat
                ORDER BY cnt DESC, cat ASC
                """
            ).fetchall()
        return [{"category": r["cat"], "count": int(r["cnt"])} for r in rows]

    # ------------------------------------------------------------------
    # User Profile
    # ------------------------------------------------------------------

    def get_profile_value(self, key: str, default: Any = None) -> Any:
        with self.read_conn() as conn:
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = ?",
                (key,),
            ).fetchone()
        if not row:
            return default
        return _json_loads(row["value_json"], default)

    def set_profile_value(self, key: str, value: Any) -> None:
        now = utc_now_iso()
        with self.write_conn() as conn:
            conn.execute(
                "INSERT INTO user_profile(key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (key, _json_dumps(value), now),
            )

    def reset_user_profile(self) -> None:
        """Clear learned interest profile weights while keeping saved repos and settings intact."""
        with self.write_conn() as conn:
            conn.execute(
                "DELETE FROM user_profile WHERE key IN "
                "('sparse_weights', 'bucket_weights', 'dense_centroid', 'cold_start_summary')"
            )

    def get_recent_interactions(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM interactions ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Resource Planning & Auto-Pruning
    # ------------------------------------------------------------------

    @staticmethod
    def _format_bytes(num_bytes: int) -> str:
        val = float(max(0, num_bytes))
        if val < 1024:
            return "{0} B".format(int(val))
        if val < 1024 * 1024:
            return "{0:.1f} KB".format(val / 1024.0)
        return "{0:.2f} MB".format(val / (1024.0 * 1024.0))

    def get_storage_stats(self) -> Dict[str, Any]:
        total_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = self.db_path + suffix
            if os.path.isfile(p):
                try:
                    total_bytes += os.path.getsize(p)
                except OSError:
                    pass

        with self.read_conn() as conn:
            repos_cnt = int(conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0])
            filtered_cnt = int(conn.execute("SELECT COUNT(*) FROM repos WHERE is_filtered = 1").fetchone()[0])
            saved_cnt = int(conn.execute("SELECT COUNT(*) FROM saved_repos").fetchone()[0])
            interactions_cnt = int(conn.execute("SELECT COUNT(*) FROM interactions").fetchone()[0])
            snapshots_cnt = int(conn.execute("SELECT COUNT(*) FROM star_snapshots").fetchone()[0])

        return {
            "db_bytes": total_bytes,
            "db_size_human": self._format_bytes(total_bytes),
            "repos": repos_cnt,
            "filtered_repos": filtered_cnt,
            "saved_repos": saved_cnt,
            "interactions": interactions_cnt,
            "star_snapshots": snapshots_cnt,
        }

    def prune_storage(
        self,
        max_unsaved_repos: int = 500,
        repo_ttl_days: int = 30,
        noise_ttl_days: int = 14,
        dismissed_ttl_days: int = 60,
        interaction_ttl_days: int = 30,
        max_snapshots_per_repo: int = 20,
        max_profile_features: int = 1500,
        run_vacuum: bool = True,
    ) -> Dict[str, Any]:
        """Prune expired caches while preserving all saved repos and learned profile."""
        now = datetime.now(timezone.utc)
        noise_cutoff = (now - timedelta(days=max(0, noise_ttl_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
        dismissed_cutoff = (now - timedelta(days=max(0, dismissed_ttl_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
        repo_cutoff = (now - timedelta(days=max(0, repo_ttl_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
        eff_interaction_ttl = max(int(interaction_ttl_days), int(repo_ttl_days))
        interaction_cutoff = (now - timedelta(days=max(0, eff_interaction_ttl))).strftime("%Y-%m-%dT%H:%M:%SZ")

        deleted_repos = 0
        deleted_interactions = 0
        deleted_snapshots = 0

        with self.write_conn() as conn:
            # 1. Expired filtered noise repos (never touch saved)
            cur = conn.execute(
                """
                DELETE FROM repos
                WHERE is_filtered = 1
                  AND id NOT IN (SELECT repo_id FROM saved_repos)
                  AND fetched_at < ?
                """,
                (noise_cutoff,),
            )
            deleted_repos += cur.rowcount

            # 2. Expired dismissed repos (never touch saved)
            cur = conn.execute(
                """
                DELETE FROM repos
                WHERE id IN (SELECT DISTINCT repo_id FROM interactions WHERE event_type = 'dismiss')
                  AND id NOT IN (SELECT repo_id FROM saved_repos)
                  AND fetched_at < ?
                """,
                (dismissed_cutoff,),
            )
            deleted_repos += cur.rowcount

            # 3. Expired unsaved active repos (not saved, not dismissed)
            cur = conn.execute(
                """
                DELETE FROM repos
                WHERE is_filtered = 0
                  AND id NOT IN (SELECT repo_id FROM saved_repos)
                  AND id NOT IN (SELECT DISTINCT repo_id FROM interactions WHERE event_type = 'dismiss')
                  AND fetched_at < ?
                """,
                (repo_cutoff,),
            )
            deleted_repos += cur.rowcount

            # 4. Cap remaining unsaved active repos to max_unsaved_repos (oldest first)
            if max_unsaved_repos >= 0:
                excess_rows = conn.execute(
                    """
                    SELECT id FROM repos
                    WHERE is_filtered = 0
                      AND id NOT IN (SELECT repo_id FROM saved_repos)
                      AND id NOT IN (SELECT DISTINCT repo_id FROM interactions WHERE event_type = 'dismiss')
                    ORDER BY fetched_at DESC, id DESC
                    LIMIT -1 OFFSET ?
                    """,
                    (int(max_unsaved_repos),),
                ).fetchall()
                if excess_rows:
                    ids_to_del = [(int(r["id"]),) for r in excess_rows]
                    cur = conn.executemany("DELETE FROM repos WHERE id = ?", ids_to_del)
                    deleted_repos += cur.rowcount

            # 5. Delete expired transient interaction logs (preserve 'save' and 'dismiss')
            cur = conn.execute(
                """
                DELETE FROM interactions
                WHERE event_type IN ('impression', 'dwell', 'quick_skip', 'media_interact', 'open_repo', 'open_demo')
                  AND created_at < ?
                """,
                (interaction_cutoff,),
            )
            deleted_interactions += cur.rowcount

            # 6. Trim star_snapshots to at most max_snapshots_per_repo per repo
            if max_snapshots_per_repo > 0:
                cur = conn.execute(
                    """
                    DELETE FROM star_snapshots
                    WHERE id IN (
                        SELECT id FROM (
                            SELECT id,
                                   ROW_NUMBER() OVER (PARTITION BY repo_id ORDER BY captured_at DESC, id DESC) AS rn
                            FROM star_snapshots
                        )
                        WHERE rn > ?
                    )
                    """,
                    (int(max_snapshots_per_repo),),
                )
                deleted_snapshots += cur.rowcount

            # 7. Compact sparse_weights if it exceeds max_profile_features
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = 'sparse_weights'"
            ).fetchone()
            if row:
                weights = _json_loads(row["value_json"], {})
                if isinstance(weights, dict) and len(weights) > max_profile_features:
                    top_items = sorted(
                        weights.items(),
                        key=lambda kv: abs(float(kv[1])),
                        reverse=True,
                    )[:max_profile_features]
                    compacted = {k: v for k, v in top_items}
                    conn.execute(
                        "UPDATE user_profile SET value_json = ?, updated_at = ? WHERE key = 'sparse_weights'",
                        (_json_dumps(compacted), utc_now_iso()),
                    )

        # WAL checkpoint & optional VACUUM MUST run outside any transaction
        with self._write_lock:
            vc_conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=15.0)
            try:
                vc_conn.execute("PRAGMA busy_timeout=5000;")
                vc_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                if run_vacuum:
                    vc_conn.execute("VACUUM;")
            finally:
                vc_conn.close()

        return {
            "deleted_repos": int(deleted_repos),
            "deleted_interactions": int(deleted_interactions),
            "deleted_snapshots": int(deleted_snapshots),
            "storage": self.get_storage_stats(),
        }
