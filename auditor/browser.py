"""Headless Chromium that can only read.

Every request a page makes passes through one route handler. Anything that is
not GET or HEAD is aborted before it leaves the browser and recorded, so page
scripts cannot submit forms or call APIs that write data. Each page gets a
fresh context: no cookies or storage carry over, service workers are blocked,
WebSockets are closed on open, downloads are refused.

Images, media and fonts are not downloaded (decision: they are not needed for
text and cut load on the site); image alt text still comes from the DOM.
Scripts and stylesheets are fetched once per audit and served from memory after
that, so rendering 25 pages does not download the same files 25 times.
"""

from __future__ import annotations


import os
import time
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Route
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from auditor import config
from auditor.safe_client import ALLOWED_METHODS

SKIPPED_RESOURCE_TYPES = frozenset({"image", "media", "font"})
CACHEABLE_RESOURCE_TYPES = frozenset({"script", "stylesheet"})
MAX_CACHED_ASSET_BYTES = 5 * 1024 * 1024

_TEXT_JS = "() => document.body ? document.body.innerText : ''"
_ALTS_JS = """() => Array.from(document.images).slice(0, 300)
  .map(i => ({src: i.currentSrc || i.src || '', alt: i.alt || ''}))"""


class BrowserNotInstalled(RuntimeError):
    pass


def use_project_browsers() -> None:
    """Point Playwright at the project's own browser folder unless the user chose another.

    The default (%LOCALAPPDATA%\\ms-playwright) is unreliable on Windows: a packaged app
    such as the Claude desktop app has its AppData writes redirected, so a browser it
    installs there is invisible to an ordinary terminal. The project folder is the same
    for everyone.
    """
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(config.BROWSERS_DIR))


@dataclass
class RenderResult:
    url: str
    final_url: str
    status: int | None
    html: str | None
    text: str | None
    img_alts: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None


class LockedBrowser:
    def __init__(
        self,
        user_agent: str = config.CRAWLER_USER_AGENT,
        nav_timeout_ms: int = config.BROWSER_NAV_TIMEOUT_MS,
        settle_ms: int = config.BROWSER_SETTLE_MS,
        skip_heavy_resources: bool = True,
    ):
        self.user_agent = user_agent
        self.nav_timeout_ms = nav_timeout_ms
        self.settle_ms = settle_ms
        self.skip_heavy_resources = skip_heavy_resources
        self._counts: Counter[tuple[str, str]] = Counter()
        self.blocked: list[dict[str, str]] = []
        self.skipped_resources = 0
        self.asset_cache_hits = 0
        self._asset_cache: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self._pw = None
        self._browser = None

    # Lifecycle ------------------------------------------------------------
    def __enter__(self) -> "LockedBrowser":
        use_project_browsers()
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=True)
        except PlaywrightError as exc:
            # __exit__ does not run when __enter__ fails: stop Playwright here, or its event
            # loop is left running and every later LockedBrowser fails with a confusing error.
            self._pw.stop()
            self._pw = None
            if "Executable doesn't exist" in str(exc):
                raise BrowserNotInstalled(
                    f"Chromium is not installed in {config.BROWSERS_DIR}. "
                    "Run: python -m auditor.setup_browser"
                ) from None
            raise
        return self

    def __exit__(self, *exc) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._pw is not None:
            self._pw.stop()
            self._pw = None

    # Request gate -----------------------------------------------------------
    def _on_route(self, route: Route) -> None:
        req = route.request
        method = req.method.upper()
        if method not in ALLOWED_METHODS:
            self.blocked.append({"method": method, "url": req.url})
            if req.is_navigation_request():
                # Aborting a navigation (e.g. form.submit()) makes Chromium swap in its error
                # page and the rendered text is lost. A local 204 cancels the navigation and
                # keeps the current page. Either way nothing is sent to the site.
                route.fulfill(status=204, body="")
            else:
                route.abort("blockedbyclient")
            return
        if self.skip_heavy_resources and req.resource_type in SKIPPED_RESOURCE_TYPES:
            self.skipped_resources += 1
            route.abort("blockedbyclient")
            return
        if method == "GET" and req.resource_type in CACHEABLE_RESOURCE_TYPES:
            self._serve_asset(route)
            return
        self._counts[(urlsplit(req.url).netloc.lower(), method)] += 1
        route.continue_()

    def _serve_asset(self, route: Route) -> None:
        """Scripts and stylesheets: fetch once per audit, then serve from memory.

        Every page gets a fresh context (no cookies or storage), so without this the
        browser would download the same files again for each page.
        """
        url = route.request.url
        cached = self._asset_cache.get(url)
        if cached is not None:
            self.asset_cache_hits += 1
            status, headers, body = cached
            route.fulfill(status=status, headers=headers, body=body)
            return
        self._counts[(urlsplit(url).netloc.lower(), "GET")] += 1
        try:
            resp = route.fetch()
            body = resp.body()
        except PlaywrightError:
            route.abort("failed")
            return
        # The body is already decoded, so encoding and length headers no longer apply.
        headers = {k: v for k, v in resp.headers.items()
                   if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
        if resp.status == 200 and len(body) <= MAX_CACHED_ASSET_BYTES:
            self._asset_cache[url] = (resp.status, headers, body)
        route.fulfill(status=resp.status, headers=headers, body=body)

    # Rendering ------------------------------------------------------------
    def render(self, url: str) -> RenderResult:
        if self._browser is None:
            raise RuntimeError("use LockedBrowser as a context manager")
        context = self._browser.new_context(
            user_agent=self.user_agent,
            service_workers="block",
            accept_downloads=False,
            java_script_enabled=True,
        )
        context.route("**/*", self._on_route)
        context.route_web_socket("**/*", lambda ws: ws.close())
        page = context.new_page()
        try:
            try:
                # "commit" returns once the page's own response arrives. Waiting for load inside
                # goto would hang if a script starts a (blocked) navigation while the page loads.
                resp = page.goto(url, wait_until="commit", timeout=self.nav_timeout_ms)
            except (PlaywrightTimeout, PlaywrightError) as exc:
                return RenderResult(url, url, None, None, None, error=_short(exc))
            try:
                self._wait_until_parsed(page)
                try:
                    page.wait_for_load_state("networkidle", timeout=self.settle_ms)
                except PlaywrightTimeout:
                    pass  # busy pages (analytics, polling) never go idle; use what has rendered
                if page.url.startswith("chrome-error://"):
                    return RenderResult(url, page.url, resp.status if resp else None, None, None,
                                        error="browser showed an error page instead of the site")
                html, text, alts = self._snapshot(page)
            except PlaywrightError as exc:
                # One page the browser cannot handle must not stop the audit: the crawler keeps
                # its raw HTML and records the render error.
                return RenderResult(url, page.url, resp.status if resp else None, None, None, error=_short(exc))
            return RenderResult(
                url=url,
                final_url=page.url,
                status=resp.status if resp else None,
                html=html,
                text=text,
                img_alts=alts,
            )
        finally:
            context.close()

    def _wait_until_parsed(self, page) -> None:
        """Wait until the document has been parsed (readyState is no longer 'loading').

        Asks the document itself: Playwright's load-state tracking stalls after a cancelled
        navigation. Polls with evaluate() rather than wait_for_function(), which compiles its
        predicate inside the page and is refused by sites whose Content-Security-Policy
        forbids 'unsafe-eval'.
        """
        deadline = time.monotonic() + self.nav_timeout_ms / 1000
        while time.monotonic() < deadline:
            try:
                if page.evaluate("document.readyState") != "loading":
                    return
            except PlaywrightError:
                pass  # the context is being replaced (a navigation); ask again
            page.wait_for_timeout(100)

    @staticmethod
    def _snapshot(page) -> tuple[str | None, str | None, list[dict[str, str]]]:
        # A blocked navigation can briefly destroy the execution context; retry once.
        for attempt in range(2):
            try:
                return page.content(), page.evaluate(_TEXT_JS), page.evaluate(_ALTS_JS)
            except PlaywrightError:
                if attempt == 1:
                    raise
                page.wait_for_timeout(500)
        return None, None, []

    @property
    def request_counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (host, method), n in sorted(self._counts.items()):
            out.setdefault(host, {})[method] = n
        return out


def _short(exc: Exception) -> str:
    return str(exc).strip().splitlines()[0][:300]
