"""OpenAI-compatible LLM client for repo summarization, anti-spam QA, and optional embeddings."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from tikhub.http_client import HttpClient


CATEGORIES = [
    "AI / Agent",
    "开发效率",
    "创意极客",
    "Web / 前端",
    "后端 / 基础设施",
    "数据 / 可视化",
    "桌面 / 移动应用",
    "音视频 / 图形",
    "安全 / 网络",
    "自动化 / 爬虫",
]

VALID_BUCKETS = {"early_gem", "viral_hit", "creative_niche", "revival"}

_SYSTEM_PROMPT = (
    "你是资深开源技术猎手与极客编辑。请分析给定的 GitHub 仓库信息，严格返回一个 JSON 对象（不要输出其他文字）。\n"
    "要求：\n"
    "1. 识别噪音：如果是纯资源列表/awesome合集、八股文/面试题/学习路线、刷榜营销空壳（代码极少全是口号）、或纯付费商业软件的空壳包装，将 is_noise 设为 true。\n"
    "2. summary 用通俗、接地气的中文一句话说清这项目是干嘛的（<=55字），不要翻译腔。\n"
    "3. highlight 用一句简短中文点明它最酷、最值得试玩的亮点（<=40字）。\n"
    "4. bucket 必须是以下之一：early_gem（早期黑马：Star不多但增速猛）、viral_hit（全网爆款）、creative_niche（小众脑洞创意/极客玩具）、revival（老树开新花：老项目发大版本或翻红）。\n"
    "5. category 从这10个中选最贴切的一个：" + "、".join(CATEGORIES) + "。\n"
    "6. tags 返回 3~5 个简洁中英文技术/场景标签。\n"
    "7. quality_score 为 0.0~1.0 的浮点数，综合考量创意性、实用性和工程完整度。\n"
    "JSON 字段：is_noise (bool), noise_reason (str), bucket (str), summary (str), highlight (str), category (str), tags (list[str]), quality_score (float)。"
)


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = text.strip()
    # Strip markdown code fences
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        brace_match = re.search(r"\{.*\}", cleaned, re.S)
        if brace_match:
            cleaned = brace_match.group(0)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _heuristic_category(repo: Dict[str, Any]) -> str:
    text = " ".join(
        [
            str(repo.get("full_name") or ""),
            str(repo.get("description") or ""),
            str(repo.get("language") or ""),
            " ".join(repo.get("topics") or []),
        ]
    ).lower()

    rules = [
        (("llm", "agent", "rag", "openai", "deepseek", "mcp", "ai", "gpt", "diffusion", "model"), "AI / Agent"),
        (("cli", "terminal", "vim", "neovim", "devtools", "sdk", "lint", "debug", "git", "ide"), "开发效率"),
        (("react", "vue", "svelte", "css", "tailwind", "nextjs", "frontend", "ui", "canvas"), "Web / 前端"),
        (("docker", "k8s", "kubernetes", "postgres", "sqlite", "redis", "queue", "rpc", "rust", "server"), "后端 / 基础设施"),
        (("chart", "graph", "dashboard", "visualization", "analytics", "sql", "bi"), "数据 / 可视化"),
        (("tauri", "electron", "swift", "macos", "ios", "android", "flutter", "desktop"), "桌面 / 移动应用"),
        (("video", "audio", "ffmpeg", "webrtc", "shader", "3d", "webgl", "game"), "音视频 / 图形"),
        (("security", "proxy", "vpn", "auth", "pentest", "firewall", "network", "ssh"), "安全 / 网络"),
        (("scrape", "crawler", "automation", "workflow", "playwright", "bot", "rpa"), "自动化 / 爬虫"),
    ]
    for keywords, cat in rules:
        if any(kw in text for kw in keywords):
            return cat
    return "创意极客"


def heuristic_analyze_repo(repo: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic local fallback analysis when LLM API key is absent or unavailable."""
    desc = str(repo.get("description") or "").strip()
    lang = str(repo.get("language") or "").strip()
    topics = [str(t) for t in (repo.get("topics") or [])][:4]
    stars = int(repo.get("stars") or 0)
    delta_7d = int(repo.get("stars_delta_7d") or 0)
    sources = repo.get("sources") or []
    hint_bucket = str(repo.get("bucket") or "early_gem")

    bucket = hint_bucket if hint_bucket in VALID_BUCKETS else "early_gem"
    if stars >= 8000 and delta_7d >= 400:
        bucket = "viral_hit"
    elif any("hackernews" in s or "coolgithubprojects" in s or "SideProject" in s for s in sources) and stars < 4000:
        bucket = "creative_niche"
    elif repo.get("latest_release_tag") and stars >= 500:
        bucket = "revival"
    elif stars <= 2500:
        bucket = "early_gem"

    category = _heuristic_category(repo)
    tags: List[str] = []
    if lang:
        tags.append(lang)
    for t in topics:
        if t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    if not tags:
        tags = [category]

    if desc:
        summary = desc[:95] + ("…" if len(desc) > 95 else "")
    else:
        summary = "{0} 开源项目（{1}）".format(repo.get("full_name"), lang or "多语言")

    if delta_7d > 0:
        highlight = "近 7 天新增 {0} Star，社区关注度快速上升".format(delta_7d)
    elif repo.get("latest_release_tag"):
        highlight = "近期发布新版本 {0}".format(repo.get("latest_release_tag"))
    else:
        highlight = "活跃开发中的开源工程"

    quality = min(0.9, 0.52 + float(repo.get("surge_score") or 0.0) * 0.32)

    return {
        "is_noise": False,
        "noise_reason": "",
        "bucket": bucket,
        "summary": summary,
        "highlight": highlight,
        "category": category,
        "tags": tags[:5],
        "quality_score": round(quality, 3),
        "ai_translated": False,
    }


def _normalize_base_url(base_url: str) -> str:
    url = (base_url or "https://api.deepseek.com/v1").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def analyze_repo_with_ai(
    client: HttpClient,
    repo: Dict[str, Any],
    readme_excerpt: str,
    settings: Dict[str, str],
) -> Dict[str, Any]:
    """Call OpenAI-compatible Chat Completions API to summarize and QA a repo."""
    api_key = (settings.get("llm_api_key") or "").strip()
    if not api_key:
        return heuristic_analyze_repo(repo)

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    model = (settings.get("llm_model") or "deepseek-chat").strip()

    user_payload = (
        "仓库：{full_name}\n"
        "简介：{desc}\n"
        "主语言：{lang} | Topics：{topics} | License：{lic}\n"
        "Stars：{stars}（近7天 +{d7}，近24h +{d24}） | Forks：{forks}\n"
        "来源渠道：{sources} | 最新发布：{rel_tag} ({rel_at})\n"
        "README 节选：\n{readme}"
    ).format(
        full_name=repo.get("full_name", ""),
        desc=repo.get("description", "") or "无",
        lang=repo.get("language", "") or "未知",
        topics=", ".join(repo.get("topics") or []) or "无",
        lic=repo.get("license_name", "") or "未知",
        stars=repo.get("stars", 0),
        d7=repo.get("stars_delta_7d", 0),
        d24=repo.get("stars_delta_24h", 0),
        forks=repo.get("forks", 0),
        sources=", ".join(repo.get("sources") or []) or "github",
        rel_tag=repo.get("latest_release_tag", "") or "无",
        rel_at=(repo.get("latest_release_at", "") or "")[:10],
        readme=(readme_excerpt or "")[:1800],
    )

    body = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 350,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_payload},
        ],
    }

    try:
        resp = client.post_json(
            base_url + "/chat/completions",
            payload=body,
            headers={"Authorization": "Bearer " + api_key},
            timeout=25.0,
        )
        if resp.status < 200 or resp.status >= 300:
            return heuristic_analyze_repo(repo)
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return heuristic_analyze_repo(repo)
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)
        if not parsed:
            return heuristic_analyze_repo(repo)

        fallback = heuristic_analyze_repo(repo)
        bucket = str(parsed.get("bucket") or fallback["bucket"]).strip()
        if bucket not in VALID_BUCKETS:
            bucket = fallback["bucket"]

        cat = str(parsed.get("category") or fallback["category"]).strip()
        if cat not in CATEGORIES:
            cat = fallback["category"]

        tags = parsed.get("tags")
        if not isinstance(tags, list) or not tags:
            tags = fallback["tags"]
        clean_tags = [str(t).strip() for t in tags if str(t).strip()][:6]

        try:
            q_score = float(parsed.get("quality_score", fallback["quality_score"]))
        except Exception:
            q_score = fallback["quality_score"]
        q_score = max(0.0, min(1.0, q_score))

        return {
            "is_noise": bool(parsed.get("is_noise", False)),
            "noise_reason": str(parsed.get("noise_reason") or "").strip(),
            "bucket": bucket,
            "summary": str(parsed.get("summary") or fallback["summary"]).strip(),
            "highlight": str(parsed.get("highlight") or fallback["highlight"]).strip(),
            "category": cat,
            "tags": clean_tags,
            "quality_score": round(q_score, 3),
            "ai_translated": True,
        }
    except Exception:
        return heuristic_analyze_repo(repo)


_TRANSLATE_PROMPT = (
    "你是资深中文开源技术编辑。请将给定英文 GitHub 项目的介绍与 README 内容精准翻译并提炼成通俗易懂的中文速览，"
    "严格返回一个 JSON 对象（不要输出其他文字）：\n"
    "{\n"
    '  "summary": "一句话大白话中文总结这个项目是干嘛的（<=55字）",\n'
    '  "highlight": "最酷/最值得关注的亮点（<=45字）",\n'
    '  "overview": "2~3句自然流畅的中文介绍，说清它解决什么痛点、核心原理以及适合什么场景",\n'
    '  "features": ["核心特性1（简短中文）", "核心特性2", "核心特性3"],\n'
    '  "quickstart": "如果 README 中有安装/启动命令，给出简明中文说明与关键命令；没有则返回空字符串"\n'
    "}"
)


def translate_repo_with_deepseek(
    client: HttpClient,
    repo: Dict[str, Any],
    readme_text: str,
    settings: Dict[str, str],
) -> Tuple[bool, str, Dict[str, Any]]:
    """Translate a repo's description and README digest into Chinese via DeepSeek/OpenAI API."""
    api_key = (settings.get("llm_api_key") or "").strip()
    if not api_key:
        return False, "请先在设置中填写 DeepSeek API Key", {"code": "missing_api_key"}

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    model = (settings.get("llm_model") or "deepseek-chat").strip()

    user_payload = (
        "项目：{full_name}\n"
        "英文简介：{desc}\n"
        "主语言：{lang} | Topics：{topics}\n"
        "README 内容：\n{readme}"
    ).format(
        full_name=repo.get("full_name", ""),
        desc=repo.get("description", "") or "无",
        lang=repo.get("language", "") or "未知",
        topics=", ".join(repo.get("topics") or []) or "无",
        readme=(readme_text or "")[:5500],
    )

    body = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 900,
        "messages": [
            {"role": "system", "content": _TRANSLATE_PROMPT},
            {"role": "user", "content": user_payload},
        ],
    }

    try:
        resp = client.post_json(
            base_url + "/chat/completions",
            payload=body,
            headers={"Authorization": "Bearer " + api_key},
            timeout=30.0,
        )
        if resp.status < 200 or resp.status >= 300:
            return False, "翻译接口返回 HTTP {0}: {1}".format(resp.status, resp.text()[:160]), {}

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return False, "模型未返回翻译内容", {}
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)
        if not parsed:
            return False, "解析翻译结果失败，请重试", {}

        raw_feats = parsed.get("features")
        features = [str(f).strip() for f in raw_feats if str(f).strip()][:6] if isinstance(raw_feats, list) else []

        translation = {
            "summary": str(parsed.get("summary") or repo.get("ai_summary") or "").strip(),
            "highlight": str(parsed.get("highlight") or repo.get("ai_highlight") or "").strip(),
            "overview": str(parsed.get("overview") or "").strip(),
            "features": features,
            "quickstart": str(parsed.get("quickstart") or "").strip(),
        }
        return True, "翻译完成", translation
    except Exception as exc:
        return False, "翻译请求异常：{0}".format(exc), {}


def fetch_embedding(
    client: HttpClient,
    text: str,
    settings: Dict[str, str],
) -> Optional[List[float]]:
    """Optionally fetch dense embedding if embedding_model is configured."""
    api_key = (settings.get("llm_api_key") or "").strip()
    emb_model = (settings.get("embedding_model") or "").strip()
    if not api_key or not emb_model or not text.strip():
        return None

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    try:
        resp = client.post_json(
            base_url + "/embeddings",
            payload={"model": emb_model, "input": text[:1500]},
            headers={"Authorization": "Bearer " + api_key},
            timeout=15.0,
        )
        if resp.status < 200 or resp.status >= 300:
            return None
        data = resp.json()
        vec = ((data.get("data") or [{}])[0]).get("embedding")
        if isinstance(vec, list) and vec:
            return [float(x) for x in vec]
        return None
    except Exception:
        return None


def test_ai_connection(client: HttpClient, settings: Dict[str, str]) -> Tuple[bool, str]:
    """Verify OpenAI-compatible API connectivity and credentials."""
    api_key = (settings.get("llm_api_key") or "").strip()
    if not api_key:
        return False, "请先填写 API Key"

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    model = (settings.get("llm_model") or "deepseek-chat").strip()

    try:
        resp = client.post_json(
            base_url + "/chat/completions",
            payload={
                "model": model,
                "max_tokens": 16,
                "temperature": 0,
                "messages": [{"role": "user", "content": "Reply with OK"}],
            },
            headers={"Authorization": "Bearer " + api_key},
            timeout=15.0,
        )
        if 200 <= resp.status < 300:
            data = resp.json()
            reply = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
            return True, "连接成功（模型 {0} 返回：{1}）".format(model, reply.strip()[:30] or "OK")
        err_text = resp.text()[:180]
        return False, "HTTP {0}: {1}".format(resp.status, err_text)
    except Exception as exc:
        return False, "请求异常：{0}".format(exc)


_SEARCH_PLAN_PROMPT = (
    "你是 GitHub 开源项目检索与提示词优化专家。用户的输入往往是模糊、口语化、不完整、带错别字，或者只说“像 XX 一样的开源替代品”。"
    "请先真正理解用户想解决什么问题，再把他的模糊需求改写成一条清晰的优化搜索提示词，并拆解出多梯度英文 GitHub Search 关键词组合，"
    "严格返回一个 JSON 对象（不要输出其他文字）：\n"
    "{\n"
    '  "optimized_prompt": "AI 帮用户优化后的清晰中文检索提示词，写明目标场景与核心能力（<=65字）",\n'
    '  "intent_summary": "一句话短标题概括用户需求（<=35字中文）",\n'
    '  "queries": [\n'
    '    "精准检索词（2~3个核心英文词，不要用引号/OR/复杂符号）",\n'
    '    "同义词或替代工具检索词（2~3个英文词，换一种常见表达）",\n'
    '    "宽泛兜底词（1~2个最核心英文词，确保模糊场景也能召回结果）"\n'
    "  ],\n"
    '  "keywords": ["关键词1", "关键词2", "关键词3", "关键词4", "关键词5"],\n'
    '  "language_hint": "仅当用户明确指定了编程语言时填写如 Python/Rust/Swift/Go/TypeScript，否则返回空字符串",\n'
    '  "suggested_refinements": ["可选细化方向1（<=10字）", "可选细化方向2", "可选细化方向3"]\n'
    "}"
)


def plan_search_queries_with_ai(
    client: HttpClient,
    user_query: str,
    settings: Dict[str, str],
) -> Tuple[bool, Dict[str, Any]]:
    """Turn a vague or natural-language user goal into an optimized prompt and tiered GitHub search queries."""
    api_key = (settings.get("llm_api_key") or "").strip()
    if not api_key or not (user_query or "").strip():
        return False, {}

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    model = (settings.get("llm_model") or "deepseek-chat").strip()

    body = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 420,
        "messages": [
            {"role": "system", "content": _SEARCH_PLAN_PROMPT},
            {"role": "user", "content": "用户原始输入：" + user_query.strip()[:300]},
        ],
    }

    try:
        resp = client.post_json(
            base_url + "/chat/completions",
            payload=body,
            headers={"Authorization": "Bearer " + api_key},
            timeout=18.0,
        )
        if resp.status < 200 or resp.status >= 300:
            return False, {}
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return False, {}
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)
        if not parsed:
            return False, {}

        raw_queries = parsed.get("queries")
        queries = (
            [str(q).replace('"', "").strip() for q in raw_queries if str(q).strip()][:3]
            if isinstance(raw_queries, list)
            else []
        )
        if not queries:
            return False, {}

        raw_kws = parsed.get("keywords")
        keywords = (
            [str(k).strip() for k in raw_kws if str(k).strip()][:8]
            if isinstance(raw_kws, list)
            else []
        )
        raw_refs = parsed.get("suggested_refinements")
        refinements = (
            [str(r).strip()[:16] for r in raw_refs if str(r).strip()][:3]
            if isinstance(raw_refs, list)
            else []
        )
        intent_sum = str(parsed.get("intent_summary") or user_query.strip()[:35]).strip()[:50]
        opt_prompt = str(parsed.get("optimized_prompt") or intent_sum).strip()[:90]
        return True, {
            "optimized_prompt": opt_prompt,
            "intent_summary": intent_sum,
            "queries": queries,
            "keywords": keywords,
            "language_hint": str(parsed.get("language_hint") or "").strip()[:30],
            "suggested_refinements": refinements,
        }
    except Exception:
        return False, {}


_SEARCH_RERANK_PROMPT = (
    "你是资深开源选型架构师。用户给出了明确需求，请对候选 GitHub 仓库逐一评估贴合度与工程价值，"
    "严格返回一个 JSON 对象（不要输出其他文字）：\n"
    '{"results": [{"index": 0, "relevance": 88, "summary_zh": "一句话中文概括项目定位(<=45字)", '
    '"match_reason": "具体说明它为什么满足用户的需求、亮点或适用场景(<=65字)", '
    '"fit_tag": "从 最贴合/高活跃/轻量易用/全功能/早期黑马 中选1个"}]}\n'
    "规则：\n"
    "1. relevance 为 0~100 整数：完全偏题/只是名字碰瓷的给 0~30；勉强相关给 35~60；直接解决痛点给 70~100。\n"
    "2. 如果是 awesome 合集、纯文档列表、面试题或刷榜空壳，relevance 给 <=25。\n"
    "3. 覆盖输入的全部候选 index。"
)

_VALID_FIT_TAGS = {"最贴合", "高活跃", "轻量易用", "全功能", "早期黑马"}


def rerank_search_results_with_ai(
    client: HttpClient,
    user_query: str,
    intent_summary: str,
    candidates: List[Dict[str, Any]],
    settings: Dict[str, str],
) -> Tuple[bool, Dict[int, Dict[str, Any]]]:
    """Batch-evaluate candidate repos against the user's intent via LLM."""
    api_key = (settings.get("llm_api_key") or "").strip()
    if not api_key or not candidates:
        return False, {}

    base_url = _normalize_base_url(settings.get("llm_base_url") or "")
    model = (settings.get("llm_model") or "deepseek-chat").strip()

    lines: List[str] = []
    for idx, c in enumerate(candidates[:15]):
        topics = ", ".join((c.get("topics") or [])[:5])
        lines.append(
            "[{idx}] {name} | Lang:{lang} | ★{stars} | Updated:{upd} | Topics:{topics}\nDesc: {desc}".format(
                idx=idx,
                name=c.get("full_name", ""),
                lang=c.get("language") or "Unknown",
                stars=int(c.get("stars") or 0),
                upd=(c.get("pushed_at") or "")[:10],
                topics=topics or "none",
                desc=str(c.get("description") or c.get("ai_summary") or "")[:200],
            )
        )

    user_payload = "用户需求：{q}\n需求概括：{s}\n\n候选仓库列表：\n{items}".format(
        q=user_query.strip()[:300],
        s=(intent_summary or user_query).strip()[:80],
        items="\n".join(lines),
    )

    body = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": 1400,
        "messages": [
            {"role": "system", "content": _SEARCH_RERANK_PROMPT},
            {"role": "user", "content": user_payload},
        ],
    }

    try:
        resp = client.post_json(
            base_url + "/chat/completions",
            payload=body,
            headers={"Authorization": "Bearer " + api_key},
            timeout=28.0,
        )
        if resp.status < 200 or resp.status >= 300:
            return False, {}
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return False, {}
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = _extract_json_object(content)
        if not parsed or not isinstance(parsed.get("results"), list):
            return False, {}

        out: Dict[int, Dict[str, Any]] = {}
        for item in parsed["results"]:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item.get("index"))
                rel = max(0, min(100, int(round(float(item.get("relevance", 50))))))
            except Exception:
                continue
            fit_tag = str(item.get("fit_tag") or "").strip()
            if fit_tag not in _VALID_FIT_TAGS:
                fit_tag = "最贴合" if rel >= 80 else ""
            out[idx] = {
                "relevance": rel,
                "summary_zh": str(item.get("summary_zh") or "").strip()[:80],
                "match_reason": str(item.get("match_reason") or "").strip()[:110],
                "fit_tag": fit_tag,
            }
        return (len(out) > 0), out
    except Exception:
        return False, {}
