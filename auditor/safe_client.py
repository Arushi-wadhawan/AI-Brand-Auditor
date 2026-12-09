"""The only way the audit talks to the site it audits: GET and HEAD, nothing else.

Guarantees, each covered by tests/test_safe_client.py:
- Any other method raises ReadOnlyViolation before a request is built or sent.
  This is checked twice: in request() and in an httpx request hook, so even a
  direct call on the inner httpx client cannot send a POST.
- No cookies survive between requests.
- At most one request per host per MIN_SECONDS_BETWEEN_PAGES (shared with the browser).
- Every request is counted by host and method for the report.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx
from bs4.dammit import UnicodeDammit

from auditor import config

ALLOWED_METHODS = frozenset({"GET", "HEAD"})
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
DEFAULT_RETRY_AFTER_S = 5.0


class ReadOnlyViolation(RuntimeError):
    """Raised before any request with a method other than GET or HEAD is sent."""


class TooManyRedirects(RuntimeError):
    pass


def assert_read_only(method: str) -> str:
    m = method.upper()
    if m not in ALLOWED_METHODS:
        raise ReadOnlyViolation(f"{m} refused: the audit only sends GET and HEAD")
    return m


class RateLimiter:
    """Spaces requests to the same host. Shared by SafeClient and the crawler's browser fetches."""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        if self.min_interval <= 0:
            return
        with self._lock:
            last = self._last.get(host)
            if last is not None:
                delay = last + self.min_interval - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
            self._last[host] = time.monotonic()


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    content: bytes
    text: str
    redirects: list[str]
    truncated: bool
    elapsed_s: float
    retried_after_429: bool = False

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def is_html(self) -> bool:
        return self.content_type in ("text/html", "application/xhtml+xml") or (
            not self.content_type and self.text.lstrip()[:15].lower().startswith(("<!doctype html", "<html"))
        )


def host_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


class SafeClient:
    def __init__(
        self,
        user_agent: str = config.CRAWLER_USER_AGENT,
        min_interval: float = config.MIN_SECONDS_BETWEEN_PAGES,
        timeout: float = config.HTTP_TIMEOUT_S,
        max_redirects: int = config.MAX_REDIRECTS,
        max_bytes: int = config.MAX_RESPONSE_BYTES,
        limiter: RateLimiter | None = None,
        retry_429_max_wait: float = config.RETRY_429_MAX_WAIT_S,
    ):
        self.user_agent = user_agent
        self.retry_429_max_wait = retry_429_max_wait
        self.max_redirects = max_redirects
        self.max_bytes = max_bytes
        self.limiter = limiter or RateLimiter(min_interval)
        self._counts: Counter[tuple[str, str]] = Counter()
        self._client = httpx.Client(
            follow_redirects=False,  # followed by hand so every hop is counted and rate-limited
            timeout=timeout,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            event_hooks={"request": [self._guard]},
        )

    @staticmethod
    def _guard(request: httpx.Request) -> None:
        assert_read_only(request.method)

    # Public API ---------------------------------------------------------
    def get(self, url: str, *, user_agent: str | None = None, headers: dict[str, str] | None = None) -> FetchResult:
        return self.request("GET", url, user_agent=user_agent, headers=headers)

    def head(self, url: str, *, user_agent: str | None = None, headers: dict[str, str] | None = None) -> FetchResult:
        return self.request("HEAD", url, user_agent=user_agent, headers=headers)

    def request(
        self, method: str, url: str, *, user_agent: str | None = None, headers: dict[str, str] | None = None
    ) -> FetchResult:
        method = assert_read_only(method)
        hdrs = dict(headers or {})
        if user_agent:
            hdrs["User-Agent"] = user_agent
        result = self._request_once(method, url, hdrs)
        if result.status == 429 and self.retry_429_max_wait > 0:
            # Polite retry: wait as long as the site asks (capped), then try once more.
            time.sleep(_retry_after_seconds(result.headers.get("retry-after"), self.retry_429_max_wait))
            result = self._request_once(method, url, hdrs)
            result.retried_after_429 = True
        return result

    def _request_once(self, method: str, url: str, hdrs: dict[str, str]) -> FetchResult:
        start = time.monotonic()
        redirects: list[str] = []
        current = url
        for _ in range(self.max_redirects + 1):
            self._client.cookies.clear()
            host = host_of(current)
            self.limiter.wait(host)
            req = self._client.build_request(method, current, headers=hdrs)
            self._counts[(host, method)] += 1
            resp = self._client.send(req, stream=True)
            try:
                location = resp.headers.get("location")
                if resp.status_code in REDIRECT_CODES and location:
                    redirects.append(current)
                    current = urljoin(current, location)
                    continue
                content, truncated = (b"", False) if method == "HEAD" else self._read_capped(resp)
                return FetchResult(
                    url=url,
                    final_url=str(resp.url),
                    status=resp.status_code,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    content=content,
                    text=_decode(content, resp.charset_encoding),
                    redirects=redirects,
                    truncated=truncated,
                    elapsed_s=round(time.monotonic() - start, 3),
                )
            finally:
                resp.close()
                self._client.cookies.clear()
        raise TooManyRedirects(f"more than {self.max_redirects} redirects from {url}")

    def _read_capped(self, resp: httpx.Response) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        size = 0
        for chunk in resp.iter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size >= self.max_bytes:
                return b"".join(chunks)[: self.max_bytes], True
        return b"".join(chunks), False

    @property
    def request_counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (host, method), n in sorted(self._counts.items()):
            out.setdefault(host, {})[method] = n
        return out

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SafeClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _retry_after_seconds(value: str | None, cap: float) -> float:
    """Seconds from a Retry-After header (seconds form only; dates and junk use the default)."""
    try:
        wait = float(value) if value is not None else DEFAULT_RETRY_AFTER_S
    except ValueError:
        wait = DEFAULT_RETRY_AFTER_S
    return max(0.0, min(wait, cap))


def _decode(content: bytes, declared: str | None) -> str:
    if not content:
        return ""
    if declared:
        try:
            return content.decode(declared, errors="replace")
        except LookupError:
            pass
    return UnicodeDammit(content, is_html=True).unicode_markup or content.decode("utf-8", errors="replace")
