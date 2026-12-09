"""Intent-to-repo natural-language search and engineering quality ranking."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from difflib import SequenceMatcher
import math
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from tikhub.ai_client import (
    heuristic_analyze_repo,
    plan_search_queries_with_ai,
    rerank_search_results_with_ai,
)
from tikhub.db import Database, utc_now_iso
from tikhub.enrichment import check_rule_noise, og_image_url
from tikhub.http_client import HttpClient
from tikhub.recommender import extract_repo_features


_INTENT_TERM_MAP = [
    (("pdf", "文档解析"), "pdf markdown convert parser"),
    (("ocr", "文字识别", "图片转文字"), "ocr text recognition"),
    (("markdown", "md"), "markdown"),
    (("视频", "剪辑", "转码"), "video ffmpeg editor"),
    (("字幕", "语音转文字", "音频转文字"), "subtitle whisper transcription"),
    (("爬虫", "抓取", "采集"), "scraper crawler automation"),
    (("记账", "账本", "财务", "预算"), "personal finance expense tracker"),
    (("番茄钟", "专注", "倒计时"), "pomodoro timer menubar"),
    (("菜单栏", "状态栏"), "menubar statusbar macos"),
    (("笔记", "知识库", "双链"), "notes knowledge base markdown"),
    (("翻译", "对照翻译"), "translator translation"),
    (("下载", "下载器"), "downloader cli gui"),
    (("截图", "录屏", "贴图"), "screenshot screen recorder"),
    (("剪贴板",), "clipboard manager"),
    (("画图", "白板", "流程图", "架构图"), "whiteboard diagram draw"),
    (("监控", "面板", "探针", "仪表盘"), "monitoring dashboard metrics"),
    (("部署", "容器", "自托管"), "self-hosted docker deploy"),
    (("代理", "抓包", "隧道"), "proxy tunnel network"),
    (("电子书", "阅读器", "epub"), "ebook epub reader"),
    (("音乐", "播放器", "播客"), "music audio player"),
    (("邮件", "邮箱"), "email client server"),
    (("日历", "日程", "待办", "todo"), "calendar task todo"),
    (("聊天", "客服", "对话"), "chat llm ui"),
    (("搜索", "全文检索"), "search engine fulltext"),
    (("本地", "离线"), "local offline"),
    (("桌面", "客户端"), "desktop app"),
    (("macos", "mac", "苹果电脑"), "macos"),
    (("ai", "大模型", "智能体", "agent"), "ai agent llm"),
    (("生图", "文生图", "图生图", "ai绘画", "ai画图", "绘图", "出图", "图像生成", "扩散模型", "flux", "comfyui"), "image generation stable diffusion flux comfyui"),
    (("生视频", "文生视频", "图生视频", "视频生成"), "video generation ai diffusion"),
    (("语音合成", "tts", "配音", "声音克隆", "克隆声音"), "tts voice cloning speech synthesis"),
    (("rag", "知识检索"), "rag vector knowledge"),
    (("数据库", "管理"), "database gui client"),
]

_LANG_HINTS = [
    ("python", "Python"),
    ("rust", "Rust"),
    ("golang", "Go"),
    ("go语言", "Go"),
    ("swift", "Swift"),
    ("swiftui", "Swift"),
    ("typescript", "TypeScript"),
    ("javascript", "JavaScript"),
    ("java", "Java"),
    ("c++", "C++"),
]

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_+#.-]{2,}")
_CN_CHUNK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _fuzzy_text_match_score(needle: str, haystack_words: List[str], haystack_blob: str) -> float:
    """Return 0.0..1.0 fuzzy match strength (exact substring + typo-tolerant SequenceMatcher + CN bigrams)."""
    kw = (needle or "").strip().lower()
    if not kw or not haystack_blob:
        return 0.0
    if kw in haystack_blob:
        return 1.0
    # Chinese fuzzy bigram overlap
    if any("\u4e00" <= ch <= "\u9fff" for ch in kw) and len(kw) >= 2:
        bigrams = [kw[i : i + 2] for i in range(len(kw) - 1)]
        hits = sum(1 for bg in bigrams if bg in haystack_blob)
        if hits > 0:
            return min(0.88, 0.45 + 0.43 * (hits / float(len(bigrams))))
    # Typo / near-spelling tolerance for ASCII tokens
    if len(kw) >= 4 and haystack_words:
        best = 0.0
        for w in haystack_words:
            if abs(len(w) - len(kw)) > 3:
                continue
            ratio = SequenceMatcher(None, kw, w).ratio()
            if ratio > best:
                best = ratio
        if best >= 0.74:
            return best * 0.9
    return 0.0


def heuristic_plan_search_queries(user_query: str) -> Dict[str, Any]:
    """Deterministic zero-LLM fallback query planner for vague Chinese/English user goals."""
    raw = (user_query or "").strip()
    lower = raw.lower()

    language_hint = ""
    for needle, lang_name in _LANG_HINTS:
        if needle in lower:
            language_hint = lang_name
            break

    mapped_terms: List[str] = []
    for triggers, eng in _INTENT_TERM_MAP:
        if any(t in lower for t in triggers):
            for word in eng.split():
                if word not in mapped_terms:
                    mapped_terms.append(word)

    ascii_words = [
        w.strip(".-_")
        for w in _ASCII_WORD_RE.findall(raw)
        if len(w.strip(".-_")) >= 2 and not w.isdigit()
    ]
    for w in ascii_words:
        wl = w.lower()
        if wl not in mapped_terms and wl != language_hint.lower():
            mapped_terms.append(wl)

    # Also support fuzzy English typos against our known dev vocabulary
    if ascii_words:
        vocab = [
            "markdown", "whisper", "pomodoro", "obsidian", "notion", "ffmpeg", "sqlite",
            "postgres", "docker", "kubernetes", "playwright", "selenium", "deepseek",
            "ollama", "rag", "clipboard", "screenshot", "translator", "downloader",
        ]
        for w in ascii_words:
            wl = w.lower()
            if wl not in mapped_terms and len(wl) >= 4:
                for target in vocab:
                    if SequenceMatcher(None, wl, target).ratio() >= 0.75 and target not in mapped_terms:
                        mapped_terms.insert(0, target)
                        break

    cn_chunks = _CN_CHUNK_RE.findall(raw)
    default_refs = ["高星成熟方案", "轻量易上手", "近期活跃新作"]

    if not mapped_terms:
        fallback_q = raw[:80]
        return {
            "optimized_prompt": "寻找「{0}」相关的开源工程（按贴合度与活跃度精选）".format(raw[:40]),
            "intent_summary": raw[:35],
            "queries": [fallback_q],
            "keywords": ([w for w in raw.split() if len(w) >= 2] + cn_chunks)[:6],
            "language_hint": language_hint,
            "suggested_refinements": default_refs,
        }

    q1 = " ".join(mapped_terms[:3])
    queries = [q1]
    if len(mapped_terms) > 3:
        q2 = " ".join(mapped_terms[:2] + [mapped_terms[3]])
        if q2 != q1:
            queries.append(q2)
    elif len(ascii_words) >= 2:
        q2 = " ".join(ascii_words[:3])
        if q2.lower() != q1.lower():
            queries.append(q2)

    # Broader 3rd fallback query for fuzzy recall
    q3 = " ".join(mapped_terms[:2])
    if q3 and q3 not in queries:
        queries.append(q3)

    opt_prompt = "搜索 {0} 开源工具（关键词：{1}{2}）".format(
        raw[:28],
        " / ".join(mapped_terms[:4]),
        "，限定 " + language_hint if language_hint else "",
    )

    return {
        "optimized_prompt": opt_prompt[:85],
        "intent_summary": raw[:35],
        "queries": queries[:3],
        "keywords": (mapped_terms[:6] + cn_chunks)[:8],
        "language_hint": language_hint,
        "suggested_refinements": default_refs,
    }


def _parse_iso_utc(iso_str: str) -> Optional[datetime]:
    if not iso_str:
        return None
    try:
        cleaned = iso_str.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def format_activity_label(pushed_at: str) -> Tuple[int, str]:
    """Score repository freshness (0-100) and produce a concise Chinese label."""
    dt = _parse_iso_utc(pushed_at)
    if dt is None:
        return 40, "更新时间未知"

    days = max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 86400))
    if days <= 1:
        return 100, "今天更新"
    if days <= 7:
        return 98, "{0} 天前更新".format(days)
    if days <= 30:
        return 90, "{0} 天前更新".format(days)
    if days <= 90:
        months = max(1, days // 30)
        return 80, "{0} 个月前更新".format(months)
    if days <= 180:
        months = max(3, days // 30)
        return 66, "{0} 个月前更新".format(months)
    if days <= 365:
        months = max(6, days // 30)
        return 48, "{0} 个月前更新".format(months)
    if days <= 730:
        return 30, "1 年前更新"
    years = max(2, days // 365)
    return 14, "{0} 年前更新".format(years)


def compute_repo_quality_metrics(repo: Dict[str, Any], keywords: List[str]) -> Dict[str, Any]:
    """Compute multi-dimensional engineering quality scores (0-100)."""
    stars = max(0, int(repo.get("stars") or 0))
    forks = max(0, int(repo.get("forks") or 0))
    repo_size = max(0, int(repo.get("repo_size") or 0))
    desc = str(repo.get("description") or "").strip()
    ai_summary = str(repo.get("ai_summary") or "").strip()
    homepage = str(repo.get("homepage") or "").strip()
    license_name = str(repo.get("license_name") or "").strip()
    language = str(repo.get("language") or "").strip()
    topics = [str(t).strip().lower() for t in (repo.get("topics") or []) if str(t).strip()]
    full_name = str(repo.get("full_name") or "").lower()

    # Popularity: log-scaled stars & forks (saturates softly around ~30k stars)
    star_norm = min(1.0, math.log10(stars + 1.0) / 4.5)
    fork_norm = min(1.0, math.log10(forks + 1.0) / 3.5)
    popularity = int(round((0.75 * star_norm + 0.25 * fork_norm) * 100))

    # Activity: recency of pushed_at
    activity, activity_label = format_activity_label(str(repo.get("pushed_at") or ""))

    # Engineering completeness
    eng = 42
    if license_name and license_name.upper() != "NOASSERTION":
        eng += 15
    if len(desc) >= 18:
        eng += 12
    elif len(desc) >= 5:
        eng += 6
    if homepage:
        eng += 10
    if language and language.lower() not in {"markdown", "text"}:
        eng += 11
    if repo_size >= 60:
        eng += 5
    if stars >= 20 and forks >= max(2, int(stars * 0.03)):
        eng += 5
    engineering = max(0, min(100, eng))

    # Heuristic fuzzy keyword relevance
    clean_kws = [str(k).strip().lower() for k in keywords if str(k).strip()]
    if not clean_kws:
        heuristic_rel = 55
    else:
        hay_desc = (desc + " " + ai_summary).lower()
        hay_topics = " ".join(topics)
        hay_lang = language.lower()
        desc_words = [w.strip(".,:;!?()[]{}\"'") for w in hay_desc.split() if len(w) >= 2]
        name_words = [w for w in re.split(r"[-_/]", full_name) if len(w) >= 2]
        all_words = name_words + topics + desc_words
        matched_weight = 0.0
        max_possible = 0.0
        for kw in clean_kws:
            max_possible += 2.6
            score_kw = 0.0
            f_name = _fuzzy_text_match_score(kw, name_words, full_name)
            if f_name > 0:
                score_kw = max(score_kw, 3.0 * f_name)
            f_topics = _fuzzy_text_match_score(kw, topics, hay_topics)
            if f_topics > 0:
                score_kw = max(score_kw, 2.6 * f_topics)
            if hay_lang and kw == hay_lang:
                score_kw = max(score_kw, 2.2)
            f_desc = _fuzzy_text_match_score(kw, all_words, hay_desc)
            if f_desc > 0:
                score_kw = max(score_kw, 1.9 * f_desc)
            matched_weight += score_kw
        ratio = min(1.0, matched_weight / max(1.0, max_possible * 0.65))
        heuristic_rel = int(round(24 + ratio * 72))

    prelim_score = round(
        0.38 * heuristic_rel + 0.28 * popularity + 0.19 * activity + 0.15 * engineering,
        2,
    )

    return {
        "popularity": popularity,
        "activity": activity,
        "activity_label": activity_label,
        "engineering": engineering,
        "heuristic_relevance": heuristic_rel,
        "prelim_score": prelim_score,
    }


def _normalize_github_search_item(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    full_name = str(raw.get("full_name") or "").strip()
    if not full_name or raw.get("archived") or raw.get("disabled"):
        return None
    lic = raw.get("license")
    lic_name = ""
    if isinstance(lic, dict):
        lic_name = str(lic.get("spdx_id") or lic.get("name") or "").strip()
        if lic_name == "NOASSERTION":
            lic_name = ""
    return {
        "full_name": full_name,
        "html_url": str(raw.get("html_url") or "https://github.com/" + full_name),
        "homepage": str(raw.get("homepage") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "language": str(raw.get("language") or "").strip(),
        "topics": [str(t).strip() for t in (raw.get("topics") or []) if str(t).strip()],
        "license_name": lic_name,
        "stars": int(raw.get("stargazers_count") or 0),
        "forks": int(raw.get("forks_count") or 0),
        "open_issues": int(raw.get("open_issues_count") or 0),
        "repo_size": int(raw.get("size") or 0),
        "default_branch": str(raw.get("default_branch") or "main"),
        "created_at": str(raw.get("created_at") or ""),
        "pushed_at": str(raw.get("pushed_at") or ""),
        "sources": ["intent_search"],
        "bucket": "early_gem" if int(raw.get("stargazers_count") or 0) <= 3000 else "viral_hit",
    }


def _sort_search_items(items: List[Dict[str, Any]], sort_mode: str) -> List[Dict[str, Any]]:
    mode = (sort_mode or "quality").strip().lower()
    if mode == "stars":
        return sorted(items, key=lambda r: (int(r.get("stars") or 0), r.get("quality_score") or 0), reverse=True)
    if mode == "recent":
        return sorted(
            items,
            key=lambda r: (
                str(r.get("pushed_at") or ""),
                r.get("quality_score") or 0,
            ),
            reverse=True,
        )
    if mode == "gem":
        def _gem_key(r: Dict[str, Any]) -> float:
            stars = max(1, int(r.get("stars") or 0))
            rel = float((r.get("quality_breakdown") or {}).get("relevance") or 50)
            act = float((r.get("quality_breakdown") or {}).get("activity") or 50)
            gem_bonus = 22.0 if stars <= 3500 else (10.0 if stars <= 10000 else 0.0)
            return rel * 0.55 + act * 0.25 + gem_bonus + float(r.get("quality_score") or 0) * 0.2

        return sorted(items, key=_gem_key, reverse=True)
    return sorted(
        items,
        key=lambda r: (r.get("quality_score") or 0, int(r.get("stars") or 0)),
        reverse=True,
    )


def search_repos_by_intent(
    db: Database,
    client: HttpClient,
    query: str,
    settings: Dict[str, str],
    sort: str = "quality",
    limit: int = 12,
) -> Dict[str, Any]:
    """Search GitHub + local DB for a user's natural-language goal and rank by quality."""
    clean_query = (query or "").strip()
    if not clean_query:
        return {
            "ok": False,
            "query": "",
            "ai_used": False,
            "search_plan": {},
            "items": [],
            "total": 0,
            "rate_limited": False,
            "message": "请输入你想实现的功能或工具需求",
        }

    ai_plan_ok, ai_plan = plan_search_queries_with_ai(client, clean_query, settings)
    plan = ai_plan if ai_plan_ok else heuristic_plan_search_queries(clean_query)
    all_queries: List[str] = [q for q in (plan.get("queries") or []) if str(q).strip()][:3]
    primary_queries: List[str] = all_queries[:2]
    fallback_query: str = all_queries[2] if len(all_queries) > 2 else ""
    keywords: List[str] = [str(k).strip() for k in (plan.get("keywords") or []) if str(k).strip()]
    lang_hint = str(plan.get("language_hint") or "").strip()
    intent_summary = str(plan.get("intent_summary") or clean_query[:45]).strip()
    optimized_prompt = str(plan.get("optimized_prompt") or intent_summary).strip()
    suggested_refinements: List[str] = [
        str(r).strip() for r in (plan.get("suggested_refinements") or []) if str(r).strip()
    ][:3]

    gh_token = (settings.get("github_token") or "").strip()
    rate_limited = False
    by_name: Dict[str, Dict[str, Any]] = {}

    def _run_gh_query(idx: int, q_str: str, include_lang: bool = True) -> Tuple[List[Dict[str, Any]], bool]:
        full_q = "{0} archived:false fork:false".format(q_str.strip())
        if include_lang and lang_hint:
            full_q += " language:{0}".format(lang_hint)
        params: Dict[str, Any] = {
            "q": full_q,
            "per_page": 18 if idx == 0 else 15,
        }
        if idx > 0:
            params["sort"] = "stars"
            params["order"] = "desc"
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(params)
        resp = client.github_get_json(url, token=gh_token, timeout=16.0)
        if resp.status in (403, 429):
            return [], True
        if resp.status < 200 or resp.status >= 300:
            return [], False
        data = resp.json()
        parsed_items = []
        for raw_item in (data.get("items") or []):
            if isinstance(raw_item, dict):
                norm = _normalize_github_search_item(raw_item)
                if norm:
                    parsed_items.append(norm)
        return parsed_items, False

    if primary_queries:
        with ThreadPoolExecutor(max_workers=min(2, len(primary_queries))) as pool:
            futs = [pool.submit(_run_gh_query, idx, q_str, True) for idx, q_str in enumerate(primary_queries)]
            for fut in as_completed(futs):
                try:
                    rows, is_rl = fut.result()
                    if is_rl:
                        rate_limited = True
                    for item in rows:
                        key = item["full_name"].lower()
                        if key not in by_name:
                            by_name[key] = item
                except Exception:
                    pass

    # Merge relevant local real repos (fuzzy substring + typo match, works offline / rate-limited too)
    local_keywords = list(keywords) + [w.lower() for w in clean_query.split() if len(w) >= 2]
    for local_repo in db.get_active_repos(include_demo=False):
        key = str(local_repo.get("full_name") or "").lower()
        if not key:
            continue
        blob = " ".join(
            [
                key,
                str(local_repo.get("description") or ""),
                str(local_repo.get("ai_summary") or ""),
                str(local_repo.get("language") or ""),
                " ".join(local_repo.get("topics") or []),
                " ".join(local_repo.get("ai_tags") or []),
            ]
        ).lower()
        blob_words = [w.strip(".,:;!?()[]{}\"'") for w in re.split(r"[\s/_-]+", blob) if len(w) >= 2]
        if any(_fuzzy_text_match_score(kw, blob_words, blob) >= 0.72 for kw in local_keywords):
            if key not in by_name:
                by_name[key] = dict(local_repo)

    # Filter noise first; if hits < 5 and not rate-limited, run broader fuzzy fallback query
    non_noise_count = sum(1 for cand in by_name.values() if not check_rule_noise(cand)[0])
    if non_noise_count < 5 and not rate_limited:
        broad_q = fallback_query or (
            " ".join(primary_queries[0].split()[:2]) if primary_queries else ""
        )
        if broad_q:
            try:
                rows_fb, is_rl_fb = _run_gh_query(0, broad_q, include_lang=False)
                if is_rl_fb:
                    rate_limited = True
                for item in rows_fb:
                    key = item["full_name"].lower()
                    if key not in by_name:
                        by_name[key] = item
            except Exception:
                pass

    queries = all_queries

    # Filter noise and score deterministic metrics
    scored_pool: List[Dict[str, Any]] = []
    for candidate in by_name.values():
        is_noise, _ = check_rule_noise(candidate)
        if is_noise:
            continue
        metrics = compute_repo_quality_metrics(candidate, keywords)
        item = dict(candidate)
        item["_metrics"] = metrics
        scored_pool.append(item)

    scored_pool.sort(key=lambda r: r["_metrics"]["prelim_score"], reverse=True)
    shortlist = scored_pool[:15]

    ai_rerank_ok, ai_evals = rerank_search_results_with_ai(
        client=client,
        user_query=clean_query,
        intent_summary=intent_summary,
        candidates=shortlist,
        settings=settings,
    )

    saved_ids = db.get_saved_repo_ids()
    final_items: List[Dict[str, Any]] = []
    backup_items: List[Dict[str, Any]] = []

    for idx, cand in enumerate(shortlist):
        metrics = cand.pop("_metrics")
        ai_eval = ai_evals.get(idx) if ai_rerank_ok else None

        existing = db.get_repo_by_name(cand["full_name"])
        fallback_ai = heuristic_analyze_repo(cand)
        if existing:
            summary_zh = (
                (ai_eval and ai_eval.get("summary_zh"))
                or (existing.get("ai_summary") if existing.get("ai_translated") else "")
                or existing.get("ai_summary")
                or fallback_ai["summary"]
            )
            highlight = existing.get("ai_highlight") or (ai_eval.get("match_reason") if ai_eval else fallback_ai["highlight"])
            category = existing.get("ai_category") or fallback_ai["category"]
            tags = existing.get("ai_tags") or fallback_ai["tags"]
            preview_imgs = existing.get("preview_images") or [og_image_url(cand["full_name"])]
            star_hist = existing.get("star_history") or []
            surge_score = existing.get("surge_score") or round(metrics["popularity"] / 100.0, 3)
            readme_zh = existing.get("ai_readme_zh")
            ai_translated = bool(existing.get("ai_translated") or (ai_eval and ai_eval.get("summary_zh")))
        else:
            summary_zh = (ai_eval and ai_eval.get("summary_zh")) or fallback_ai["summary"]
            highlight = (ai_eval and ai_eval.get("match_reason")) or fallback_ai["highlight"]
            category = fallback_ai["category"]
            tags = fallback_ai["tags"]
            preview_imgs = [og_image_url(cand["full_name"])]
            star_hist = []
            surge_score = round(min(1.0, metrics["popularity"] / 100.0 * 0.7 + metrics["activity"] / 100.0 * 0.3), 3)
            readme_zh = None
            ai_translated = bool(ai_eval and ai_eval.get("summary_zh"))

        if ai_eval:
            relevance = int(ai_eval["relevance"])
            quality_score = int(
                round(
                    0.45 * relevance
                    + 0.22 * metrics["popularity"]
                    + 0.18 * metrics["activity"]
                    + 0.15 * metrics["engineering"]
                )
            )
            match_reason = ai_eval.get("match_reason") or "高度契合你的「{0}」需求".format(intent_summary)
            fit_tag = ai_eval.get("fit_tag") or ""
        else:
            relevance = int(metrics["heuristic_relevance"])
            quality_score = int(
                round(
                    0.35 * relevance
                    + 0.28 * metrics["popularity"]
                    + 0.20 * metrics["activity"]
                    + 0.17 * metrics["engineering"]
                )
            )
            matched_hits = [
                kw
                for kw in keywords[:4]
                if kw.lower()
                in (
                    cand["full_name"].lower()
                    + " "
                    + (cand.get("description") or "").lower()
                    + " "
                    + " ".join(cand.get("topics") or []).lower()
                )
            ]
            if matched_hits:
                match_reason = "关键词命中 {0} · {1}".format(
                    " / ".join(matched_hits[:3]),
                    metrics["activity_label"],
                )
            else:
                match_reason = "{0} · Star {1} · {2}".format(
                    cand.get("language") or "开源工程",
                    cand.get("stars", 0),
                    metrics["activity_label"],
                )
            fit_tag = "高活跃" if metrics["activity"] >= 90 else ("早期黑马" if int(cand.get("stars") or 0) <= 2500 else "")

        upsert_payload: Dict[str, Any] = {
            "full_name": cand["full_name"],
            "html_url": cand.get("html_url") or ("https://github.com/" + cand["full_name"]),
            "homepage": cand.get("homepage") or "",
            "description": cand.get("description") or "",
            "language": cand.get("language") or "",
            "topics": cand.get("topics") or [],
            "license_name": cand.get("license_name") or "",
            "stars": int(cand.get("stars") or 0),
            "forks": int(cand.get("forks") or 0),
            "open_issues": int(cand.get("open_issues") or 0),
            "repo_size": int(cand.get("repo_size") or 0),
            "default_branch": cand.get("default_branch") or "main",
            "created_at": cand.get("created_at") or "",
            "pushed_at": cand.get("pushed_at") or "",
            "latest_release_at": existing.get("latest_release_at") or "" if existing else "",
            "latest_release_tag": existing.get("latest_release_tag") or "" if existing else "",
            "stars_delta_24h": int(existing.get("stars_delta_24h") or 0) if existing else 0,
            "stars_delta_7d": int(existing.get("stars_delta_7d") or 0) if existing else 0,
            "surge_score": surge_score,
            "star_history": star_hist,
            "preview_images": preview_imgs,
            "embedding": existing.get("embedding") if existing else None,
            "sources": (existing.get("sources") if existing else None) or ["intent_search"],
            "bucket": (existing.get("bucket") if existing else None) or fallback_ai["bucket"],
            "ai_summary": summary_zh,
            "ai_highlight": highlight,
            "ai_category": category,
            "ai_tags": tags,
            "ai_quality_score": round(quality_score / 100.0, 3),
            "ai_translated": ai_translated,
            "ai_readme_zh": readme_zh,
            "is_filtered": 0,
            "is_demo": 0,
            "fetched_at": utc_now_iso(),
        }
        upsert_payload["feature_vec"] = extract_repo_features(upsert_payload)
        repo_id = db.upsert_repo(upsert_payload)

        enriched_card = {
            "id": repo_id,
            "full_name": cand["full_name"],
            "html_url": upsert_payload["html_url"],
            "homepage": upsert_payload["homepage"],
            "description": upsert_payload["description"],
            "language": upsert_payload["language"],
            "topics": upsert_payload["topics"],
            "license_name": upsert_payload["license_name"],
            "stars": upsert_payload["stars"],
            "forks": upsert_payload["forks"],
            "open_issues": upsert_payload["open_issues"],
            "repo_size": upsert_payload["repo_size"],
            "created_at": upsert_payload["created_at"],
            "pushed_at": upsert_payload["pushed_at"],
            "default_branch": upsert_payload["default_branch"],
            "preview_images": preview_imgs,
            "ai_summary": summary_zh,
            "ai_highlight": highlight,
            "ai_category": category,
            "ai_tags": tags,
            "ai_readme_zh": readme_zh,
            "ai_translated": ai_translated,
            "is_saved": repo_id in saved_ids,
            "quality_score": max(0, min(100, quality_score)),
            "quality_breakdown": {
                "relevance": relevance,
                "activity": metrics["activity"],
                "popularity": metrics["popularity"],
                "engineering": metrics["engineering"],
            },
            "activity_label": metrics["activity_label"],
            "match_reason": match_reason,
            "fit_tag": fit_tag,
        }

        if ai_rerank_ok and relevance < 35:
            backup_items.append(enriched_card)
        else:
            final_items.append(enriched_card)

    if len(final_items) < 3 and backup_items:
        backup_items.sort(key=lambda r: r["quality_score"], reverse=True)
        needed = 3 - len(final_items)
        final_items.extend(backup_items[:needed])

    sorted_items = _sort_search_items(final_items, sort)[:limit]
    return {
        "ok": True,
        "query": clean_query,
        "ai_used": bool(ai_plan_ok or ai_rerank_ok),
        "search_plan": {
            "optimized_prompt": optimized_prompt,
            "intent_summary": intent_summary,
            "queries": queries,
            "keywords": keywords,
            "language_hint": lang_hint,
            "suggested_refinements": suggested_refinements,
        },
        "items": sorted_items,
        "total": len(sorted_items),
        "rate_limited": rate_limited,
    }
