"""Resilient Python stdlib HTTP client with proxy and GitHub rate-limit support."""

from __future__ import annotations

from dataclasses import dataclass
import json
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional


@dataclass
class HttpResponse:
    status: int
    headers: Dict[str, str]
    body: bytes

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8", errors="replace"))


class HttpClient:
    """Thread-safe urllib wrapper supporting GitHub auth, proxies, and rate-limit tracking."""

    def __init__(self, proxy_url: str = "", timeout: float = 15.0) -> None:
        self.proxy_url = (proxy_url or "").strip()
        self.timeout = timeout
        self._ssl_ctx = ssl.create_default_context()
        self._opener = self._build_opener(self.proxy_url)
        self._lock = threading.Lock()
        self.github_rate_remaining: Optional[int] = None
        self.github_rate_reset: Optional[int] = None
        self.github_core_remaining: Optional[int] = None
        self.github_core_reset: Optional[int] = None
        self.github_search_remaining: Optional[int] = None
        self.github_search_reset: Optional[int] = None

    def _build_opener(self, proxy_url: str) -> urllib.request.OpenerDirector:
        handlers = [urllib.request.HTTPSHandler(context=self._ssl_ctx)]
        if proxy_url:
            handlers.append(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
        return urllib.request.build_opener(*handlers)

    def set_proxy(self, proxy_url: str) -> None:
        cleaned = (proxy_url or "").strip()
        if cleaned != self.proxy_url:
            self.proxy_url = cleaned
            self._opener = self._build_opener(cleaned)

    def request(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        data: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        req_headers: Dict[str, str] = {
            "User-Agent": "TikHub/0.1 (Personal GitHub Discovery App; +https://github.com)",
        }
        if headers:
            req_headers.update(headers)

        req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
        eff_timeout = timeout if timeout is not None else self.timeout

        try:
            with self._opener.open(req, timeout=eff_timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                self._update_github_limits(url, resp_headers)
                return HttpResponse(status=int(resp.status), headers=resp_headers, body=resp.read())
        except urllib.error.HTTPError as exc:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            self._update_github_limits(url, resp_headers)
            body = b""
            try:
                body = exc.read()
            except Exception:
                pass
            return HttpResponse(status=int(exc.code), headers=resp_headers, body=body)

    def _update_github_limits(self, url: str, headers: Dict[str, str]) -> None:
        if "api.github.com" not in url:
            return
        rem = headers.get("x-ratelimit-remaining")
        rst = headers.get("x-ratelimit-reset")
        is_search = "/search/" in url
        if rem is not None or rst is not None:
            with self._lock:
                if is_search:
                    if rem is not None and rem.isdigit():
                        self.github_search_remaining = int(rem)
                    if rst is not None and rst.isdigit():
                        self.github_search_reset = int(rst)
                else:
                    if rem is not None and rem.isdigit():
                        self.github_core_remaining = int(rem)
                        self.github_rate_remaining = int(rem)
                    if rst is not None and rst.isdigit():
                        self.github_core_reset = int(rst)
                        self.github_rate_reset = int(rst)

    def get_text(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Optional[str]:
        try:
            resp = self.request("GET", url, headers=headers, timeout=timeout)
            if 200 <= resp.status < 300:
                return resp.text()
            return None
        except Exception:
            return None

    def get_json(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Optional[Any]:
        try:
            resp = self.request("GET", url, headers=headers, timeout=timeout)
            if 200 <= resp.status < 300:
                return resp.json()
            return None
        except Exception:
            return None

    def post_json(
        self,
        url: str,
        payload: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        merged_headers = {"Content-Type": "application/json"}
        if headers:
            merged_headers.update(headers)
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self.request("POST", url, headers=merged_headers, data=encoded, timeout=timeout)

    def github_headers(
        self,
        token: str = "",
        accept: str = "application/vnd.github+json",
    ) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        tok = (token or "").strip()
        if tok:
            headers["Authorization"] = "Bearer " + tok
        return headers

    def github_get_json(
        self,
        url: str,
        token: str = "",
        accept: str = "application/vnd.github+json",
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        return self.request(
            "GET",
            url,
            headers=self.github_headers(token=token, accept=accept),
            timeout=timeout,
        )

    def github_put_empty(self, url: str, token: str) -> HttpResponse:
        headers = self.github_headers(token=token)
        headers["Content-Length"] = "0"
        return self.request("PUT", url, headers=headers, data=b"")
