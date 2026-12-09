"""Multi-source candidate discovery for TikHub (GitHub Trending, Search, HN, Reddit)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from tikhub.http_client import HttpClient


_GITHUB_URL_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)"
)
_STARS_INT_RE = re.compile(r"([\d,]+)\s+stars?\s+(today|this week|this month)", re.I)

_IGNORED_OWNERS = {
    "topics",
    "trending",
    "explore",
    "sponsors",
    "orgs",
    "marketplace",
    "features",
    "pricing",
    "about",
    "collections",
    "events",
    "apps",
    "settings",
    "login",
    "signup",
    "search",
    "blog",
}


def extract_github_repo_from_url(url: str) -> Optional[str]:
    """Extract normalized 'owner/repo' from a GitHub URL if valid."""
    if not url:
        return None
    m = _GITHUB_URL_RE.search(url)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if owner.lower() in _IGNORED_OWNERS:
        return None
    repo = repo.split("#")[0].split("?")[0]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo or repo.lower() in {"issues", "pulls", "releases", "wiki", "actions"}:
        return None
    return "{0}/{1}".format(owner, repo)


class _GitHubTrendingParser(HTMLParser):
    """Lightweight HTML parser for github.com/trending."""

    def __init__(self) -> None:
        super().__init__()
        self.items: List[Dict[str, Any]] = []
        self._in_article = False
        self._in_h2 = False
        self._in_repo_link = False
        self._in_desc = False
        self._in_star_delta = False
        self._capture_buf: List[str] = []
        self._current: Dict[str, Any] = {}

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        if tag == "article" and "Box-row" in cls:
            self._in_article = True
            self._current = {
                "full_name": "",
                "description": "",
                "stars_today": 0,
                "stars_week": 0,
            }
            return
        if not self._in_article:
            return
        if tag == "h2":
            self._in_h2 = True
        elif tag == "a" and self._in_h2:
            href = (attr_map.get("href") or "").strip("/")
            if href and "/" in href and len(href.split("/")) == 2:
                self._current["full_name"] = href
            self._in_repo_link = True
        elif tag == "p":
            self._in_desc = True
            self._capture_buf = []
        elif tag == "span" and "float-sm-right" in cls:
            self._in_star_delta = True
            self._capture_buf = []

    def handle_endtag(self, tag: str) -> None:
        if not self._in_article:
            return
        if tag == "article":
            if self._current.get("full_name"):
                self.items.append(self._current)
            self._in_article = False
            self._in_h2 = False
            self._in_repo_link = False
            self._in_desc = False
            self._in_star_delta = False
            self._current = {}
        elif tag == "h2":
            self._in_h2 = False
        elif tag == "a" and self._in_repo_link:
            self._in_repo_link = False
        elif tag == "p" and self._in_desc:
            text = " ".join("".join(self._capture_buf).split())
            if text and not self._current["description"]:
                self._current["description"] = text
            self._in_desc = False
            self._capture_buf = []
        elif tag == "span" and self._in_star_delta:
            text = " ".join("".join(self._capture_buf).split())
            m = _STARS_INT_RE.search(text)
            if m:
                count = int(m.group(1).replace(",", ""))
                period = m.group(2).lower()
                if "today" in period:
                    self._current["stars_today"] = count
                elif "week" in period:
                    self._current["stars_week"] = count
            self._in_star_delta = False
            self._capture_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_desc or self._in_star_delta:
            self._capture_buf.append(data)


def parse_github_trending_html(html_text: str, since: str = "daily") -> List[Dict[str, Any]]:
    """Parse GitHub Trending HTML into normalized candidate dicts."""
    parser = _GitHubTrendingParser()
    parser.feed(html_text)
    parser.close()

    candidates: List[Dict[str, Any]] = []
    source_name = "github_trending_" + since
    for item in parser.items:
        full_name = item.get("full_name", "").strip()
        if not full_name:
            continue
        candidates.append(
            {
                "full_name": full_name,
                "source": source_name,
                "description": item.get("description", ""),
                "stars_today": int(item.get("stars_today") or 0),
                "stars_week": int(item.get("stars_week") or 0),
                "hint_bucket": "viral_hit",
                "source_meta": {"trending_since": since},
            }
        )
    return candidates


def fetch_github_trending(client: HttpClient) -> List[Dict[str, Any]]:
    """Fetch GitHub Trending daily & weekly pages."""
    results: List[Dict[str, Any]] = []
    for since in ("daily", "weekly"):
        url = "https://github.com/trending?since=" + since
        html_text = client.get_text(url, timeout=12.0)
        if html_text:
            results.extend(parse_github_trending_html(html_text, since=since))
    return results


def fetch_github_breakouts(client: HttpClient, github_token: str = "") -> List[Dict[str, Any]]:
    """Query GitHub Search API for early gems, fresh breakouts, and revivals."""
    now = datetime.now(timezone.utc)
    d30 = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    d14 = (now - timedelta(days=14)).strftime("%Y-%m-%d")
    d7 = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    d180 = (now - timedelta(days=180)).strftime("%Y-%m-%d")

    queries = [
        (
            "github_search_early_gem",
            "created:>={0} stars:80..2500 fork:false".format(d30),
            "stars",
            "early_gem",
            30,
        ),
        (
            "github_search_fresh",
            "created:>={0} pushed:>={1} stars:>40 fork:false".format(d14, d7),
            "stars",
            "early_gem",
            25,
        ),
        (
            "github_search_revival",
            "created:<={0} pushed:>={1} stars:500..15000 fork:false".format(d180, d7),
            "updated",
            "revival",
            20,
        ),
    ]

    results: List[Dict[str, Any]] = []
    for src_name, q, sort, hint_bucket, per_page in queries:
        if client.github_search_remaining is not None and client.github_search_remaining < 2:
            break
        encoded_q = urllib.parse.quote(q)
        url = (
            "https://api.github.com/search/repositories"
            "?q={0}&sort={1}&order=desc&per_page={2}"
        ).format(encoded_q, sort, per_page)
        resp = client.github_get_json(url, token=github_token, timeout=12.0)
        if resp.status != 200:
            continue
        try:
            payload = resp.json()
        except Exception:
            continue
        for repo in payload.get("items") or []:
            full_name = repo.get("full_name")
            if not full_name:
                continue
            results.append(
                {
                    "full_name": full_name,
                    "source": src_name,
                    "hint_bucket": hint_bucket,
                    "prefetched_repo": repo,
                    "source_meta": {"search_query": src_name},
                }
            )
    return results


def fetch_hackernews_github(client: HttpClient, max_items: int = 80) -> List[Dict[str, Any]]:
    """Fetch Show HN & Top HN stories pointing to GitHub repositories."""
    story_ids: List[int] = []
    seen_ids = set()

    for endpoint, limit in (("showstories.json", 45), ("topstories.json", 45)):
        data = client.get_json("https://hacker-news.firebaseio.com/v0/" + endpoint, timeout=10.0)
        if isinstance(data, list):
            for sid in data[:limit]:
                if isinstance(sid, int) and sid not in seen_ids:
                    seen_ids.add(sid)
                    story_ids.append(sid)
                if len(story_ids) >= max_items:
                    break

    if not story_ids:
        return []

    results: List[Dict[str, Any]] = []

    def _fetch_item(sid: int) -> Optional[Dict[str, Any]]:
        item = client.get_json(
            "https://hacker-news.firebaseio.com/v0/item/{0}.json".format(sid),
            timeout=8.0,
        )
        if not isinstance(item, dict):
            return None
        url = item.get("url") or ""
        full_name = extract_github_repo_from_url(url)
        if not full_name:
            text = item.get("text") or ""
            full_name = extract_github_repo_from_url(text)
        if not full_name:
            return None
        title = item.get("title") or ""
        is_show_hn = title.lower().startswith("show hn")
        return {
            "full_name": full_name,
            "source": "hackernews",
            "hint_bucket": "creative_niche" if is_show_hn else "early_gem",
            "source_meta": {
                "hn_score": int(item.get("score") or 0),
                "hn_comments": int(item.get("descendants") or 0),
                "hn_title": title,
                "is_show_hn": is_show_hn,
            },
        }

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(_fetch_item, sid) for sid in story_ids]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    results.append(res)
            except Exception:
                pass
    return results


def fetch_reddit_github(client: HttpClient) -> List[Dict[str, Any]]:
    """Fetch GitHub links from curated tech subreddits."""
    subreddits = ["coolgithubprojects", "SideProject", "LocalLLaMA", "programming", "opensource"]
    results: List[Dict[str, Any]] = []

    def _fetch_sub(sub: str) -> List[Dict[str, Any]]:
        url = "https://www.reddit.com/r/{0}/hot.json?limit=25".format(sub)
        data = client.get_json(url, timeout=10.0)
        if not isinstance(data, dict):
            return []
        children = (data.get("data") or {}).get("children") or []
        found: List[Dict[str, Any]] = []
        for child in children:
            post = (child or {}).get("data") or {}
            candidate_urls = [post.get("url") or "", post.get("selftext") or ""]
            full_name = None
            for text in candidate_urls:
                full_name = extract_github_repo_from_url(text)
                if full_name:
                    break
            if not full_name:
                continue
            hint = "creative_niche" if sub in {"coolgithubprojects", "SideProject"} else "early_gem"
            found.append(
                {
                    "full_name": full_name,
                    "source": "reddit_r_" + sub,
                    "hint_bucket": hint,
                    "source_meta": {
                        "reddit_sub": sub,
                        "reddit_score": int(post.get("score") or 0),
                        "reddit_comments": int(post.get("num_comments") or 0),
                        "reddit_title": post.get("title") or "",
                    },
                }
            )
        return found

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_fetch_sub, sub) for sub in subreddits]
        for fut in as_completed(futures):
            try:
                results.extend(fut.result())
            except Exception:
                pass
    return results


def collect_all_candidates(
    client: HttpClient,
    github_token: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Run all 4 discovery channels concurrently and merge deduplicated candidates."""
    channel_counts: Dict[str, int] = {
        "github_trending": 0,
        "github_search": 0,
        "hackernews": 0,
        "reddit": 0,
    }
    raw_items: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=4) as pool:
        fut_map = {
            pool.submit(fetch_github_trending, client): "github_trending",
            pool.submit(fetch_github_breakouts, client, github_token): "github_search",
            pool.submit(fetch_hackernews_github, client): "hackernews",
            pool.submit(fetch_reddit_github, client): "reddit",
        }
        for fut in as_completed(fut_map):
            channel = fut_map[fut]
            try:
                items = fut.result()
                channel_counts[channel] = len(items)
                raw_items.extend(items)
            except Exception:
                channel_counts[channel] = 0

    merged: Dict[str, Dict[str, Any]] = {}
    for item in raw_items:
        full_name = item["full_name"].strip()
        key = full_name.lower()
        if key not in merged:
            merged[key] = {
                "full_name": full_name,
                "sources": [item["source"]],
                "stars_today": int(item.get("stars_today") or 0),
                "stars_week": int(item.get("stars_week") or 0),
                "hint_bucket": item.get("hint_bucket") or "early_gem",
                "prefetched_repo": item.get("prefetched_repo"),
                "source_meta": dict(item.get("source_meta") or {}),
            }
        else:
            entry = merged[key]
            if item["source"] not in entry["sources"]:
                entry["sources"].append(item["source"])
            entry["stars_today"] = max(entry["stars_today"], int(item.get("stars_today") or 0))
            entry["stars_week"] = max(entry["stars_week"], int(item.get("stars_week") or 0))
            if not entry.get("prefetched_repo") and item.get("prefetched_repo"):
                entry["prefetched_repo"] = item["prefetched_repo"]
            entry["source_meta"].update(item.get("source_meta") or {})
            # Prefer specific community / early gem hints over generic viral_hit
            if entry["hint_bucket"] == "viral_hit" and item.get("hint_bucket") in {
                "creative_niche",
                "early_gem",
                "revival",
            }:
                entry["hint_bucket"] = item["hint_bucket"]

    return list(merged.values()), channel_counts
