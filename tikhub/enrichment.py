"""Repo hydration, rule-based noise filtering, README image extraction, and star surge curves."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from tikhub.http_client import HttpClient


_NOISE_NAME_RE = re.compile(
    r"(^|[-_/])(awesome|curated-list|cheatsheet|cheat-sheet|roadmap|interview|leetcode|algorithm-notes|"
    r"study-notes|free-books|books-pdf|ebooks|resources|tutorials|100-days|learn-[a-z0-9]+|"
    r"system-design-primer|coding-interview|public-apis)($|[-_/])",
    re.I,
)

_NOISE_TEXT_RE = re.compile(
    r"(curated\s+list\s+of|awesome\s+list|collection\s+of\s+(awesome|resources|links|papers|books)|"
    r"interview\s+(prep|preparation|questions|guide)|八股文|面试题|面经|学习路线|电子书合集|"
    r"资源大全|导航站|免费书|考研|刷题指南|roadmap\s+to\s+becom)",
    re.I,
)

_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)
_HTML_VIDEO_POSTER_RE = re.compile(r"<video\b[^>]*?\bposter\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)
_LINK_LAST_PAGE_RE = re.compile(r"[?&]page=(\d+)[^>]*>;\s*rel=\"last\"")

_BADGE_DOMAINS_OR_KEYWORDS = (
    "shields.io",
    "badgen.net",
    "badge.fury.io",
    "codecov.io",
    "coveralls.io",
    "travis-ci.",
    "circleci.com",
    "github.com/workflows",
    "/actions/workflows/",
    "badge.svg",
    "star-history.com",
    "api.star-history.com",
    "contrib.rocks",
    "opencollective.com",
    "buymeacoffee.com",
    "ko-fi.com",
    "patreon.com",
    "discord.com/api/guilds",
    "img.shields.io",
    "visitor-badge",
    "hits.seeyoufarm.com",
    "komarev.com/ghpvc",
    "repobeats.axiom.co",
    "ossinsight.io",
    "gitpod.io/button",
    "codespaces/badge",
    "vercel.com/button",
    "railway.app/button",
    "colab.research.google.com/assets/colab-badge",
)

_PROMO_FILENAME_RE = re.compile(
    r"(badge|shield|license|sponsor|donate|coffee|discord|twitter|follow|button|counter|stats|metrics|"
    r"trophy|streak|favicon|\.ico(\?|$))",
    re.I,
)


def og_image_url(full_name: str) -> str:
    """Return GitHub's auto-generated social preview OpenGraph image URL."""
    return "https://opengraph.githubassets.com/1/{0}".format(full_name)


def check_rule_noise(repo_meta: Dict[str, Any]) -> Tuple[bool, str]:
    """Return (is_noise, reason) using fast deterministic heuristics."""
    full_name = str(repo_meta.get("full_name") or "")
    repo_name = full_name.split("/")[-1] if "/" in full_name else full_name
    desc = str(repo_meta.get("description") or "")
    topics = [str(t).lower() for t in (repo_meta.get("topics") or [])]
    language = str(repo_meta.get("language") or "")
    stars = int(repo_meta.get("stars") or 0)
    forks = int(repo_meta.get("forks") or 0)
    repo_size = int(repo_meta.get("repo_size") or 0)
    homepage = str(repo_meta.get("homepage") or "")

    if _NOISE_NAME_RE.search(repo_name):
        return True, "资源列表/合集/面试类仓库"

    if _NOISE_TEXT_RE.search(desc):
        return True, "纯资源聚合/学习路线/面经内容"

    if "awesome" in topics or "awesome-list" in topics or "curated-list" in topics:
        return True, "Awesome 资源合集"

    # Pure Markdown/docs/no-code repo with list-like signals
    if language in {"", "Markdown", "TeX"}:
        if any(t in topics for t in ("roadmap", "interview", "books", "resources", "tutorial", "cheatsheet")):
            return True, "纯文档/教程合集仓库"
        if not language and repo_size < 40 and not homepage and stars > 300:
            return True, "无实质代码（纯文案仓库）"

    # Suspicious empty star-spam check
    if stars >= 500 and forks < 3 and repo_size < 15 and not language:
        return True, "疑似刷榜空壳仓库（高 Star 极低 Fork 且无代码）"

    return False, ""


def _resolve_image_url(raw_url: str, full_name: str, default_branch: str) -> Optional[str]:
    url = (raw_url or "").strip().strip("<>\"'")
    if not url or url.startswith("data:") or url.startswith("#"):
        return None
    if url.startswith("//"):
        url = "https:" + url

    if url.startswith("http://") or url.startswith("https://"):
        # Convert github.com/owner/repo/blob/branch/path -> raw.githubusercontent.com
        m = re.match(
            r"^https?://github\.com/([^/]+/[^/]+)/blob/([^/]+)/(.*)$",
            url,
        )
        if m:
            path_part = m.group(3).split("?")[0]
            return "https://raw.githubusercontent.com/{0}/{1}/{2}".format(
                m.group(1), m.group(2), path_part
            )
        # Convert github.com/owner/repo/raw/branch/path
        m_raw = re.match(
            r"^https?://github\.com/([^/]+/[^/]+)/raw/([^/]+)/(.*)$",
            url,
        )
        if m_raw:
            return "https://raw.githubusercontent.com/{0}/{1}/{2}".format(
                m_raw.group(1), m_raw.group(2), m_raw.group(3)
            )
        return url

    # Relative path inside repo
    cleaned = url.lstrip("/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return "https://raw.githubusercontent.com/{0}/{1}/{2}".format(
        full_name, default_branch or "main", cleaned
    )


def _is_badge_or_noise_image(url: str, alt: str = "") -> bool:
    low = url.lower()
    alt_low = (alt or "").lower()
    for bad in _BADGE_DOMAINS_OR_KEYWORDS:
        if bad in low:
            return True
    if _PROMO_FILENAME_RE.search(low):
        return True
    if any(w in alt_low for w in ("badge", "license", "build status", "coverage", "sponsor", "star history")):
        return True
    # Filter tiny SVG badges while keeping genuine SVG diagrams only if explicitly named diagram/arch
    path_only = low.split("?")[0]
    if path_only.endswith(".svg") and not any(
        k in low for k in ("arch", "diagram", "flow", "screenshot", "demo", "preview", "logo")
    ):
        return True
    return False


def extract_readme_images(
    readme_text: str,
    full_name: str,
    default_branch: str = "main",
    max_images: int = 4,
) -> List[str]:
    """Extract high-signal demo GIFs and screenshots from README, falling back to GitHub OG."""
    candidates: List[Tuple[int, str]] = []
    seen = set()

    if readme_text:
        matches: List[Tuple[str, str]] = []
        for alt, raw_url in _MD_IMG_RE.findall(readme_text):
            matches.append((raw_url, alt))
        for raw_url in _HTML_VIDEO_POSTER_RE.findall(readme_text):
            matches.append((raw_url, "demo"))
        for raw_url in _HTML_IMG_RE.findall(readme_text):
            matches.append((raw_url, ""))

        for idx, (raw_url, alt) in enumerate(matches):
            resolved = _resolve_image_url(raw_url, full_name, default_branch)
            if not resolved or resolved in seen:
                continue
            if _is_badge_or_noise_image(resolved, alt):
                continue
            seen.add(resolved)
            low = resolved.lower().split("?")[0]
            alt_low = alt.lower()

            # Higher priority = smaller rank tuple
            score = 50
            if low.endswith(".gif") or low.endswith(".webp"):
                score = 10
            elif any(k in low or k in alt_low for k in ("demo", "screenshot", "preview", "ui", "showcase", "screen")):
                score = 20
            elif low.endswith((".png", ".jpg", ".jpeg")):
                score = 35
            # Slight preference for earlier appearance among same tier
            candidates.append((score * 1000 + idx, resolved))

    candidates.sort(key=lambda pair: pair[0])
    chosen = [url for _, url in candidates[:max_images]]
    og = og_image_url(full_name)
    if og not in chosen:
        if len(chosen) < max_images:
            chosen.append(og)
        elif not chosen:
            chosen = [og]
    return chosen


def _parse_iso_date(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        if ts.endswith("Z"):
            return datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except Exception:
        try:
            return datetime.strptime(ts[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            return None


def compute_surge_metrics(
    total_stars: int,
    star_history: List[Dict[str, Any]],
    stars_today_hint: int = 0,
    stars_week_hint: int = 0,
    created_at: str = "",
    source_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, float]:
    """Compute (stars_delta_24h, stars_delta_7d, normalized surge_score in [0, 1])."""
    now = datetime.now(timezone.utc)
    delta_24h = int(stars_today_hint or 0)
    delta_7d = int(stars_week_hint or 0)

    if star_history and len(star_history) >= 2:
        ordered = sorted(star_history, key=lambda p: p["date"])
        d7_cutoff = (now - timedelta(days=7)).strftime("%Y-%m-%d")
        d1_cutoff = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        d3_cutoff = (now - timedelta(days=3)).strftime("%Y-%m-%d")

        # Interpolate value at d7_cutoff when points span across it
        before_7d = [pt for pt in ordered if pt["date"] <= d7_cutoff]
        after_7d = [pt for pt in ordered if pt["date"] > d7_cutoff]
        base_7d: Optional[int] = None
        if before_7d and after_7d:
            p_prev = before_7d[-1]
            p_next = after_7d[0]
            dt_prev = _parse_iso_date(p_prev["date"])
            dt_next = _parse_iso_date(p_next["date"])
            dt_target = now - timedelta(days=7)
            if dt_prev and dt_next and dt_next > dt_prev:
                ratio = (dt_target - dt_prev).total_seconds() / (dt_next - dt_prev).total_seconds()
                ratio = max(0.0, min(1.0, ratio))
                base_7d = int(p_prev["stars"] + (p_next["stars"] - p_prev["stars"]) * ratio)
            else:
                base_7d = int(p_prev["stars"])
        elif before_7d:
            base_7d = int(before_7d[-1]["stars"])
        else:
            created_dt = _parse_iso_date(created_at)
            if created_dt and (now - created_dt).days <= 8:
                base_7d = 0
            else:
                first_dt = _parse_iso_date(ordered[0]["date"])
                last_dt = _parse_iso_date(ordered[-1]["date"])
                if first_dt and last_dt and (last_dt - first_dt).days >= 1:
                    span = max(1, (last_dt - first_dt).days)
                    est_7d = int((int(ordered[-1]["stars"]) - int(ordered[0]["stars"])) * (7.0 / span))
                    delta_7d = max(delta_7d, max(0, est_7d))
        if base_7d is not None:
            delta_7d = max(delta_7d, max(0, total_stars - base_7d))

        # Only use d1_cutoff baseline if we actually have a snapshot within the last 3 days
        recent_1d = [pt for pt in ordered if d3_cutoff <= pt["date"] <= d1_cutoff]
        if recent_1d:
            base_1d = int(recent_1d[-1]["stars"])
            delta_24h = max(delta_24h, max(0, total_stars - base_1d))

    if delta_24h == 0 and delta_7d > 0:
        delta_24h = max(1, delta_7d // 7)
    if delta_7d < delta_24h:
        delta_7d = delta_24h

    # Hybrid surge score: balances absolute velocity AND early-stage relative breakout speed
    abs_velocity = min(1.0, math.log1p(max(0, delta_7d)) / math.log1p(3500.0))
    daily_velocity = min(1.0, math.log1p(max(0, delta_24h)) / math.log1p(600.0))
    rel_growth = min(1.0, float(delta_7d) / float(max(total_stars, 60)) * 1.4)

    buzz = 0.0
    if source_meta:
        hn_score = int(source_meta.get("hn_score") or 0)
        rd_score = int(source_meta.get("reddit_score") or 0)
        buzz = min(0.18, math.log1p(hn_score + rd_score) / math.log1p(1000.0) * 0.18)

    surge = 0.42 * abs_velocity + 0.23 * daily_velocity + 0.25 * rel_growth + buzz
    surge = max(0.0, min(1.0, round(surge, 4)))
    return int(delta_24h), int(delta_7d), surge


def _merge_snapshots_into_history(
    sampled: List[Dict[str, Any]],
    snapshots: List[Dict[str, Any]],
    total_stars: int,
) -> List[Dict[str, Any]]:
    by_date: Dict[str, int] = {}
    for pt in sampled:
        d = str(pt.get("date") or "")[:10]
        if d:
            by_date[d] = max(by_date.get(d, 0), int(pt.get("stars") or 0))
    for snap in snapshots:
        d = str(snap.get("captured_at") or "")[:10]
        if d:
            by_date[d] = max(by_date.get(d, 0), int(snap.get("stars") or 0))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    by_date[today] = max(by_date.get(today, 0), int(total_stars))

    ordered = [{"date": d, "stars": by_date[d]} for d in sorted(by_date.keys())]
    # Enforce non-decreasing curve
    running_max = 0
    for pt in ordered:
        if pt["stars"] < running_max:
            pt["stars"] = running_max
        else:
            running_max = pt["stars"]
    return ordered


def sample_github_star_history(
    client: HttpClient,
    full_name: str,
    total_stars: int,
    created_at: str,
    github_token: str = "",
    snapshots: Optional[List[Dict[str, Any]]] = None,
    stars_week_hint: int = 0,
) -> List[Dict[str, Any]]:
    """Sample stargazers timestamps (Star-History technique) within GitHub rate budget."""
    snapshots = snapshots or []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Decide whether we can afford GitHub stargazer pagination calls
    rem = client.github_rate_remaining
    has_token = bool((github_token or "").strip())
    can_sample = total_stars >= 15 and (
        (has_token and (rem is None or rem > 15))
        or (not has_token and total_stars <= 40000 and (rem is None or rem > 20))
    )

    sampled_points: List[Dict[str, Any]] = []
    created_date = (created_at or "")[:10]
    if created_date:
        sampled_points.append({"date": created_date, "stars": 1})

    if can_sample:
        per_page = 100
        est_pages = max(1, min(400, (total_stars + per_page - 1) // per_page))
        # GitHub caps pagination at 400 pages (40k stars)
        if est_pages <= 1:
            page_nums = [1]
        else:
            sample_count = 6 if has_token else 2
            if sample_count == 2:
                page_nums = [max(1, est_pages - 2), est_pages]
            else:
                step = max(1, est_pages // (sample_count - 1))
                page_nums = sorted({min(est_pages, 1 + i * step) for i in range(sample_count - 1)} | {est_pages})

        for p in page_nums:
            if client.github_rate_remaining is not None and client.github_rate_remaining < 5:
                break
            url = "https://api.github.com/repos/{0}/stargazers?per_page={1}&page={2}".format(
                full_name, per_page, p
            )
            resp = client.github_get_json(
                url,
                token=github_token,
                accept="application/vnd.github.star+json",
                timeout=10.0,
            )
            if resp.status != 200:
                # Check if Link header shows fewer actual pages
                break
            try:
                rows = resp.json()
            except Exception:
                break
            if not isinstance(rows, list) or not rows:
                break
            first_ts = (rows[0].get("starred_at") or "")[:10]
            last_ts = (rows[-1].get("starred_at") or "")[:10]
            if first_ts:
                star_num = min(total_stars, (p - 1) * per_page + 1)
                sampled_points.append({"date": first_ts, "stars": star_num})
            if last_ts and last_ts != first_ts:
                star_num_end = min(total_stars, (p - 1) * per_page + len(rows))
                sampled_points.append({"date": last_ts, "stars": star_num_end})

    # If stargazer sampling yielded too few points (e.g., unauthenticated >40k or rate-limited),
    # synthesize anchor points from created_at, weekly trending hint, and local snapshots.
    if len(sampled_points) < 3 and stars_week_hint > 0:
        d7 = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        sampled_points.append({"date": d7, "stars": max(1, total_stars - int(stars_week_hint))})

    history = _merge_snapshots_into_history(sampled_points, snapshots, total_stars)
    if len(history) == 1:
        # Ensure at least two points for SVG rendering
        prev_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        prev_stars = max(0, total_stars - int(stars_week_hint or 0))
        history = [{"date": prev_date, "stars": prev_stars}, {"date": today, "stars": total_stars}]
    return history


def fetch_readme_raw(client: HttpClient, full_name: str, default_branch: str = "main") -> str:
    """Fetch raw README text from raw.githubusercontent.com without using GitHub API quota."""
    branches: List[str] = []
    for b in (default_branch, "main", "master"):
        if b and b not in branches:
            branches.append(b)
    for branch in branches:
        for fname in ("README.md", "readme.md", "README.MD", "README.rst"):
            raw_url = "https://raw.githubusercontent.com/{0}/{1}/{2}".format(
                full_name, branch, fname
            )
            txt = client.get_text(raw_url, timeout=8.0)
            if txt:
                return txt
    return ""


def hydrate_candidate(
    client: HttpClient,
    candidate: Dict[str, Any],
    github_token: str = "",
    existing_snapshots: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch full GitHub metadata, README visual previews, filter noise, and build surge curve."""
    full_name = candidate["full_name"]
    raw_repo = candidate.get("prefetched_repo")

    if not raw_repo:
        resp = client.github_get_json(
            "https://api.github.com/repos/{0}".format(full_name),
            token=github_token,
            timeout=10.0,
        )
        if resp.status != 200:
            return None
        try:
            raw_repo = resp.json()
        except Exception:
            return None

    if raw_repo.get("archived") or raw_repo.get("disabled") or raw_repo.get("fork"):
        return None

    canonical_name = raw_repo.get("full_name") or full_name
    license_info = raw_repo.get("license") or {}
    license_name = license_info.get("spdx_id") or license_info.get("name") or ""
    if license_name == "NOASSERTION":
        license_name = ""

    default_branch = raw_repo.get("default_branch") or "main"
    repo_meta: Dict[str, Any] = {
        "full_name": canonical_name,
        "html_url": raw_repo.get("html_url") or ("https://github.com/" + canonical_name),
        "homepage": raw_repo.get("homepage") or "",
        "description": raw_repo.get("description") or candidate.get("description") or "",
        "language": raw_repo.get("language") or "",
        "topics": list(raw_repo.get("topics") or []),
        "license_name": license_name,
        "stars": int(raw_repo.get("stargazers_count") or 0),
        "forks": int(raw_repo.get("forks_count") or 0),
        "open_issues": int(raw_repo.get("open_issues_count") or 0),
        "repo_size": int(raw_repo.get("size") or 0),
        "default_branch": default_branch,
        "created_at": raw_repo.get("created_at") or "",
        "pushed_at": raw_repo.get("pushed_at") or "",
        "sources": list(candidate.get("sources") or []),
        "source_meta": dict(candidate.get("source_meta") or {}),
    }

    is_noise, reason = check_rule_noise(repo_meta)
    if is_noise:
        repo_meta["is_filtered"] = True
        repo_meta["filter_reason"] = reason
        repo_meta["preview_images"] = [og_image_url(canonical_name)]
        repo_meta["star_history"] = []
        return repo_meta

    # Fetch README raw text (raw.githubusercontent.com doesn't consume API rate limit!)
    readme_text = fetch_readme_raw(client, canonical_name, default_branch=default_branch)

    repo_meta["preview_images"] = extract_readme_images(
        readme_text, canonical_name, default_branch=default_branch
    )
    repo_meta["readme_excerpt"] = readme_text[:2800] if readme_text else ""

    # Optionally check latest release for older repos (revival signal)
    latest_release_at = ""
    latest_release_tag = ""
    created_dt = _parse_iso_date(repo_meta["created_at"])
    is_older_repo = created_dt is not None and (datetime.now(timezone.utc) - created_dt).days > 120
    if is_older_repo and (client.github_rate_remaining is None or client.github_rate_remaining > 10):
        rel_resp = client.github_get_json(
            "https://api.github.com/repos/{0}/releases/latest".format(canonical_name),
            token=github_token,
            timeout=8.0,
        )
        if rel_resp.status == 200:
            try:
                rel_data = rel_resp.json()
                latest_release_at = rel_data.get("published_at") or rel_data.get("created_at") or ""
                latest_release_tag = rel_data.get("tag_name") or ""
            except Exception:
                pass

    repo_meta["latest_release_at"] = latest_release_at
    repo_meta["latest_release_tag"] = latest_release_tag

    history = sample_github_star_history(
        client=client,
        full_name=canonical_name,
        total_stars=repo_meta["stars"],
        created_at=repo_meta["created_at"],
        github_token=github_token,
        snapshots=existing_snapshots,
        stars_week_hint=int(candidate.get("stars_week") or 0),
    )
    d24, d7, surge = compute_surge_metrics(
        total_stars=repo_meta["stars"],
        star_history=history,
        stars_today_hint=int(candidate.get("stars_today") or 0),
        stars_week_hint=int(candidate.get("stars_week") or 0),
        created_at=repo_meta["created_at"],
        source_meta=repo_meta["source_meta"],
    )

    repo_meta["star_history"] = history
    repo_meta["stars_delta_24h"] = d24
    repo_meta["stars_delta_7d"] = d7
    repo_meta["surge_score"] = surge
    repo_meta["bucket"] = candidate.get("hint_bucket") or (
        "revival" if (is_older_repo and latest_release_at) else "early_gem"
    )
    repo_meta["is_filtered"] = False
    repo_meta["filter_reason"] = ""
    return repo_meta
