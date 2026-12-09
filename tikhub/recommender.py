"""Mini TikTok-inspired real-time recommendation engine for GitHub repos."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from tikhub.db import Database, utc_now_iso
from tikhub.http_client import HttpClient


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "into", "using",
    "based", "open", "source", "tool", "tools", "project", "app", "simple", "fast",
    "modern", "easy", "build", "made", "written", "github", "repo", "you", "can",
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}")

BUCKET_LABELS = {
    "early_gem": "早期黑马",
    "viral_hit": "全网爆款",
    "creative_niche": "脑洞创意",
    "revival": "老树开新花",
}


def _tokenize(text: str) -> List[str]:
    if not text:
        return []
    tokens = []
    for raw in _TOKEN_RE.findall(text.lower()):
        cleaned = raw.strip(".-_")
        if len(cleaned) >= 2 and cleaned not in _STOPWORDS and not cleaned.isdigit():
            tokens.append(cleaned)
    return tokens


def extract_repo_features(repo: Dict[str, Any]) -> Dict[str, float]:
    """Build an L2-normalized sparse feature vector for a repo."""
    weights: Dict[str, float] = {}

    def _add(key: str, val: float) -> None:
        if key:
            weights[key] = weights.get(key, 0.0) + val

    lang = str(repo.get("language") or "").strip().lower()
    if lang:
        _add("lang:" + lang, 1.3)

    cat = str(repo.get("ai_category") or "").strip()
    if cat:
        _add("cat:" + cat, 1.8)

    bucket = str(repo.get("bucket") or "").strip()
    if bucket:
        _add("bucket:" + bucket, 0.7)

    for tag in repo.get("ai_tags") or []:
        t = str(tag).strip().lower()
        if t:
            _add("tag:" + t, 1.4)

    for topic in repo.get("topics") or []:
        tp = str(topic).strip().lower()
        if tp:
            _add("topic:" + tp, 1.2)

    desc_text = "{0} {1}".format(repo.get("description") or "", repo.get("ai_summary") or "")
    for kw in _tokenize(desc_text)[:18]:
        _add("kw:" + kw, 0.55)

    norm = math.sqrt(sum(v * v for v in weights.values()))
    if norm > 0:
        for k in list(weights.keys()):
            weights[k] = round(weights[k] / norm, 5)
    return weights


def _cosine_sparse(vec_a: Dict[str, float], vec_b: Dict[str, float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    for k, va in vec_a.items():
        norm_a += va * va
        if k in vec_b:
            dot += va * vec_b[k]
    if norm_a <= 0.0:
        return 0.0
    norm_b = sum(vb * vb for vb in vec_b.values())
    if norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _cosine_dense(vec_a: Optional[List[float]], vec_b: Optional[List[float]]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def sync_cold_start_from_github(
    db: Database,
    client: HttpClient,
    username: str,
    github_token: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """Fetch user's public GitHub Stars to initialize interest profile."""
    clean_user = (username or "").strip().lstrip("@")
    if not clean_user:
        return False, "请先填写 GitHub 用户名", {}

    url = "https://api.github.com/users/{0}/starred?per_page=100&sort=created&direction=desc".format(
        clean_user
    )
    resp = client.github_get_json(url, token=github_token, timeout=15.0)
    if resp.status == 404:
        return False, "未找到 GitHub 用户：{0}".format(clean_user), {}
    if resp.status != 200:
        return False, "读取 GitHub Stars 失败（HTTP {0}）".format(resp.status), {}

    try:
        starred_list = resp.json()
    except Exception:
        return False, "解析 GitHub Stars 响应失败", {}

    if not isinstance(starred_list, list):
        return False, "GitHub 返回格式异常", {}

    existing_weights = db.get_profile_value("sparse_weights", {}) or {}
    cold_weights: Dict[str, float] = {}
    lang_counter: Counter = Counter()
    topic_counter: Counter = Counter()

    total = len(starred_list)
    for idx, item in enumerate(starred_list):
        if not isinstance(item, dict):
            continue
        # Recent stars get slightly higher weight
        recency = 1.0 - (idx / float(max(total, 1))) * 0.45
        lang = str(item.get("language") or "").strip()
        if lang:
            lang_counter[lang] += 1
        for tp in item.get("topics") or []:
            topic_counter[str(tp).strip()] += 1

        pseudo_repo = {
            "language": lang,
            "topics": item.get("topics") or [],
            "description": item.get("description") or "",
            "ai_summary": "",
            "ai_category": "",
            "ai_tags": [],
            "bucket": "",
        }
        feats = extract_repo_features(pseudo_repo)
        for k, v in feats.items():
            cold_weights[k] = cold_weights.get(k, 0.0) + v * recency * 0.55

    # Normalize & blend with any existing online weights
    if cold_weights:
        max_abs = max(abs(v) for v in cold_weights.values()) or 1.0
        for k in list(cold_weights.keys()):
            cold_weights[k] = round((cold_weights[k] / max_abs) * 1.8, 4)

    merged: Dict[str, float] = dict(existing_weights)
    for k, v in cold_weights.items():
        merged[k] = max(-3.0, min(4.0, round(merged.get(k, 0.0) * 0.5 + v, 4)))

    summary = {
        "username": clean_user,
        "starred_sampled": total,
        "top_languages": [k for k, _ in lang_counter.most_common(5)],
        "top_topics": [k for k, _ in topic_counter.most_common(6)],
        "synced_at": utc_now_iso(),
    }

    db.set_profile_value("sparse_weights", merged)
    db.set_profile_value("cold_start_summary", summary)
    db.update_settings({"github_username": clean_user, "last_cold_start_at": summary["synced_at"]})

    msg = "已从 {0} 同步 {1} 个 Star 项目冷启动画像（偏好：{2}）".format(
        clean_user,
        total,
        "、".join(summary["top_languages"][:3]) or "多元技术栈",
    )
    return True, msg, summary


def _compute_interaction_delta(event_type: str, watch_ms: int) -> Tuple[str, float]:
    """Map user behavior into normalized event name and learning signal delta."""
    if event_type == "github_star":
        return "github_star", 0.45
    if event_type == "save":
        return "save", 0.35
    if event_type == "unsave":
        return "unsave", -0.35
    if event_type in ("open_repo", "open_demo"):
        return event_type, 0.22
    if event_type == "media_interact":
        return "media_interact", 0.10
    if event_type == "dismiss":
        return "dismiss", -0.50
    if event_type == "quick_skip":
        return "quick_skip", -0.08
    if event_type == "dwell":
        ms = max(0, int(watch_ms or 0))
        if ms < 1800:
            return "quick_skip", -0.08
        if ms < 4500:
            return "dwell", 0.02
        if ms < 15000:
            return "dwell", round(0.06 + (ms - 4500) / 10500.0 * 0.10, 4)
        return "dwell", 0.18
    return event_type, 0.0


def _is_search_only_repo(repo: Dict[str, Any]) -> bool:
    """Return True if this repo only entered SQLite via an ad-hoc intent search."""
    sources = repo.get("sources") or []
    return bool(sources) and all(str(s).strip() == "intent_search" for s in sources)


def record_interaction_and_update(
    db: Database,
    repo_id: int,
    event_type: str,
    watch_ms: int = 0,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Log interaction and update user interest weights in real time (TikTok Monolith spirit)."""
    repo = db.get_repo_by_id(repo_id)
    if not repo:
        return {"ok": False, "error": "repo_not_found"}

    eff_event, delta = _compute_interaction_delta(event_type, watch_ms)
    # Ad-hoc search saves shouldn't hijack the Discovery Feed interest profile
    if meta and meta.get("source") == "search" and abs(delta) > 1e-6:
        delta = round(delta * 0.30, 4)
    capped_ms = min(120000, max(0, int(watch_ms or 0)))
    db.log_interaction(repo_id, eff_event, watch_ms=capped_ms, meta=meta)

    if abs(delta) > 1e-6:
        feats = repo.get("feature_vec") or extract_repo_features(repo)
        sparse_weights: Dict[str, float] = db.get_profile_value("sparse_weights", {}) or {}
        for k, val in feats.items():
            updated = sparse_weights.get(k, 0.0) + delta * float(val)
            sparse_weights[k] = round(max(-3.0, min(4.0, updated)), 5)
        db.set_profile_value("sparse_weights", sparse_weights)

        bucket = str(repo.get("bucket") or "early_gem")
        bucket_weights: Dict[str, float] = db.get_profile_value("bucket_weights", {}) or {}
        cur_b = float(bucket_weights.get(bucket, 1.0))
        bucket_weights[bucket] = round(max(0.4, min(2.0, cur_b + delta * 0.15)), 4)
        db.set_profile_value("bucket_weights", bucket_weights)

        repo_emb = repo.get("embedding")
        if isinstance(repo_emb, list) and repo_emb and delta > 0:
            centroid = db.get_profile_value("dense_centroid", None)
            alpha = min(0.35, max(0.05, delta * 0.4))
            if isinstance(centroid, list) and len(centroid) == len(repo_emb):
                new_c = [(1.0 - alpha) * c + alpha * x for c, x in zip(centroid, repo_emb)]
            else:
                new_c = list(repo_emb)
            db.set_profile_value("dense_centroid", new_c)

    return {"ok": True, "effective_event": eff_event, "delta": delta}


def _build_reason_tag(
    repo: Dict[str, Any],
    interest_score: float,
    is_explore: bool,
    matched_label: str,
) -> str:
    bucket = repo.get("bucket") or "early_gem"
    bucket_cn = BUCKET_LABELS.get(bucket, "精选项目")
    d7 = int(repo.get("stars_delta_7d") or 0)
    d24 = int(repo.get("stars_delta_24h") or 0)
    sources = repo.get("sources") or []

    parts: List[str] = [bucket_cn]

    if d7 >= 20:
        parts.append("近 7 天 +{0}★".format(d7))
    elif d24 >= 5:
        parts.append("今日 +{0}★".format(d24))
    elif any("hackernews" in s for s in sources):
        parts.append("HN 热议")
    elif any("reddit" in s for s in sources):
        parts.append("Reddit 社区热推")

    if is_explore:
        parts.append("跨界探索")
    elif interest_score >= 0.58 and matched_label:
        parts.append("契合你的 {0} 偏好".format(matched_label))
    elif repo.get("latest_release_tag"):
        parts.append("新发 {0}".format(repo["latest_release_tag"]))
    elif repo.get("ai_category"):
        parts.append(str(repo["ai_category"]))

    return " · ".join(parts[:3])


def _best_matched_label(repo: Dict[str, Any], sparse_weights: Dict[str, float]) -> str:
    feats = repo.get("feature_vec") or extract_repo_features(repo)
    best_key = ""
    best_contrib = 0.0
    for k, v in feats.items():
        contrib = sparse_weights.get(k, 0.0) * v
        if contrib > best_contrib:
            best_contrib = contrib
            best_key = k
    if best_contrib <= 0.05 or ":" not in best_key:
        return str(repo.get("ai_category") or repo.get("language") or "")
    prefix, val = best_key.split(":", 1)
    if prefix == "lang":
        return val.capitalize()
    if prefix == "cat":
        return val
    if prefix in ("tag", "topic"):
        return val
    return str(repo.get("ai_category") or "")


def get_ranked_feed(
    db: Database,
    limit: int = 20,
    exclude_ids: Optional[Set[int]] = None,
    channel: str = "all",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Score, diversify, and inject ~20% exploration slots into the recommendation feed."""
    exclude_ids = set(exclude_ids or set())
    dismissed_ids = db.get_dismissed_repo_ids()
    seen_ids = db.get_seen_repo_ids()
    saved_ids = db.get_saved_repo_ids()

    counts = db.count_repos()
    # Prefer real scraped repos once available; show demo only when no real active repos exist
    include_demo = counts["real_active"] == 0
    all_candidates = [
        r for r in db.get_active_repos(include_demo=include_demo)
        if not _is_search_only_repo(r)
    ]

    clean_channel = (channel or "all").strip()
    if clean_channel and clean_channel != "all":
        if clean_channel in BUCKET_LABELS:
            all_candidates = [r for r in all_candidates if r.get("bucket") == clean_channel]
        else:
            all_candidates = [r for r in all_candidates if r.get("ai_category") == clean_channel]

    # Filter out dismissed, already-in-client-queue, and previously seen repos
    fresh_pool = [
        r for r in all_candidates
        if r["id"] not in dismissed_ids
        and r["id"] not in exclude_ids
        and r["id"] not in seen_ids
    ]

    sparse_weights: Dict[str, float] = db.get_profile_value("sparse_weights", {}) or {}
    bucket_weights: Dict[str, float] = db.get_profile_value("bucket_weights", {}) or {}
    dense_centroid = db.get_profile_value("dense_centroid", None)
    has_profile = any(abs(v) > 0.02 for v in sparse_weights.values())

    if not fresh_pool:
        return [], {
            "pool_exhausted": bool(all_candidates),
            "has_profile": has_profile,
            "total_active": len(all_candidates),
            "unseen_remaining": 0,
        }

    pool_exhausted = False
    total_signal = sum(abs(v) for v in sparse_weights.values())
    profile_confidence = min(1.0, total_signal / 14.0) if has_profile else 0.0
    w_interest = 0.44 * profile_confidence
    w_surge = 0.62 - 0.34 * profile_confidence
    w_quality = 0.30 - 0.14 * profile_confidence
    w_bucket = 0.08 + 0.04 * profile_confidence

    scored_items: List[Dict[str, Any]] = []
    for repo in fresh_pool:
        feats = repo.get("feature_vec") or extract_repo_features(repo)
        sparse_sim = _cosine_sparse(feats, sparse_weights) if has_profile else 0.0
        dense_sim = _cosine_dense(repo.get("embedding"), dense_centroid)
        raw_sim = 0.65 * sparse_sim + 0.35 * dense_sim if dense_sim != 0.0 else sparse_sim
        # Map cosine [-1, 1] -> [0, 1]
        interest_score = max(0.0, min(1.0, (raw_sim + 1.0) * 0.5)) if has_profile else 0.5

        surge_score = float(repo.get("surge_score") or 0.0)
        quality_score = float(repo.get("ai_quality_score") or 0.5)
        b_weight = float(bucket_weights.get(repo.get("bucket") or "early_gem", 1.0))
        bucket_boost = max(0.0, min(1.0, (b_weight - 0.4) / 1.6))

        final_score = (
            w_interest * interest_score
            + w_surge * surge_score
            + w_quality * quality_score
            + w_bucket * bucket_boost
        )

        matched_label = _best_matched_label(repo, sparse_weights) if has_profile else ""
        scored_items.append(
            {
                "repo": repo,
                "final_score": final_score,
                "interest_score": interest_score,
                "surge_score": surge_score,
                "matched_label": matched_label,
            }
        )

    # Greedy diversity re-ranking with every 5th slot (~20%) dedicated to E&E exploration
    remaining = sorted(scored_items, key=lambda x: x["final_score"], reverse=True)
    selected: List[Dict[str, Any]] = []
    seen_cats: Counter = Counter()
    seen_topics: Counter = Counter()
    last_cat = ""
    last_owner = ""
    recent_buckets: List[str] = []

    target_count = min(limit, len(remaining))
    for slot_idx in range(target_count):
        is_explore_slot = (slot_idx + 1) % 5 == 0 and len(remaining) >= 3

        best_pos = 0
        best_adj_score = -1e9
        for idx, item in enumerate(remaining):
            repo = item["repo"]
            cat = str(repo.get("ai_category") or "")
            owner = str(repo.get("full_name", "").split("/")[0]).lower()
            bucket = str(repo.get("bucket") or "")
            item_topics = {
                str(t).strip().lower()
                for t in list(repo.get("topics") or []) + list(repo.get("ai_tags") or [])
                if str(t).strip()
            }

            if is_explore_slot:
                # Exploration favors high surge/quality in underrepresented categories or novel directions
                novelty = 1.0 / (1.0 + seen_cats[cat])
                adj = (
                    0.45 * item["surge_score"]
                    + 0.30 * float(repo.get("ai_quality_score") or 0.5)
                    + 0.25 * novelty
                )
            else:
                adj = item["final_score"]

            if cat:
                if cat == last_cat:
                    adj -= 0.18
                adj -= min(0.20, 0.05 * seen_cats[cat])
            if item_topics:
                repeat_hits = sum(1 for t in item_topics if seen_topics[t] > 0)
                if repeat_hits:
                    adj -= min(0.16, 0.04 * repeat_hits)
            if owner and owner == last_owner:
                adj -= 0.30
            if len(recent_buckets) >= 2 and recent_buckets[-1] == bucket and recent_buckets[-2] == bucket:
                adj -= 0.14

            if adj > best_adj_score:
                best_adj_score = adj
                best_pos = idx

        chosen = remaining.pop(best_pos)
        repo = chosen["repo"]
        cat = str(repo.get("ai_category") or "")
        owner = str(repo.get("full_name", "").split("/")[0]).lower()
        bucket = str(repo.get("bucket") or "")

        seen_cats[cat] += 1
        for t in (list(repo.get("topics") or []) + list(repo.get("ai_tags") or []))[:5]:
            tl = str(t).strip().lower()
            if tl:
                seen_topics[tl] += 1
        last_cat = cat
        last_owner = owner
        recent_buckets.append(bucket)

        card = dict(repo)
        # Omit large internal vectors from API response
        card.pop("feature_vec", None)
        card.pop("embedding", None)
        card["is_saved"] = repo["id"] in saved_ids
        card["is_explore"] = is_explore_slot
        card["score"] = round(chosen["final_score"], 4)
        card["reason_tag"] = _build_reason_tag(
            repo=repo,
            interest_score=chosen["interest_score"],
            is_explore=is_explore_slot,
            matched_label=chosen["matched_label"],
        )
        selected.append(card)

    return selected, {
        "pool_exhausted": pool_exhausted,
        "has_profile": has_profile,
        "total_active": len(all_candidates),
        "unseen_remaining": max(0, len(fresh_pool) - len(selected)),
    }
