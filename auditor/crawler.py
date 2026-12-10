"""Read-only crawler: robots.txt -> sitemap + home links -> up to N pages, raw and rendered.

All site traffic goes through SafeClient (raw) and LockedBrowser (rendered).
The crawler obeys robots.txt for its own token and spaces page fetches with
the shared rate limiter, including the browser's navigation to each page.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from lxml import etree

from auditor import config, html_text, page_types
from auditor.browser import LockedBrowser
from auditor.models import ImgAlt, Page
from auditor.robots import Robots
from auditor.safe_client import FetchResult, SafeClient, TooManyRedirects, host_of

EventSink = Callable[[dict], None]

_TYPE_PRIORITY = ["product", "pricing", "about", "faq", "category", "blog", "other"]
_MAX_SITEMAP_URLS = config.MAX_SITEMAP_URLS
# Search, cart and account pages are not content an assistant would cite, and sites
# often rate-limit them.
_UTILITY_PATH = re.compile(
    r"(^|/)(search|cart|basket|checkout|account|my-account|login|log-in|signin|sign-in|logout|"
    r"register|signup|sign-up|wishlist|password|orders?)(/|\.html?$|$)",
    re.I,
)
_MAX_GZIP_BYTES = 20 * 1024 * 1024


@dataclass
class CrawlResult:
    start_url: str
    origin: str
    pages: list[Page]
    robots: Robots
    sitemap: dict
    skipped: list[dict[str, str]] = field(default_factory=list)
    candidates_seen: int = 0
    sitemap_urls: list[str] = field(default_factory=list)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def normalise_start(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    return html_text.normalise_url(url)


# robots.txt and sitemap ---------------------------------------------------------

def fetch_robots(client: SafeClient, origin: str) -> Robots:
    url = origin + "/robots.txt"
    try:
        res = client.get(url)
    except Exception:  # network error: RFC 9309 treats the site as unreachable
        return Robots(None, None, url, now_iso())
    return Robots(res.text, res.status, url, now_iso())


def _xml_root(res: FetchResult):
    content = res.content
    if content[:2] == b"\x1f\x8b":
        content = gzip.GzipFile(fileobj=io.BytesIO(content)).read(_MAX_GZIP_BYTES)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)
    return etree.fromstring(content, parser=parser)


def _locs(root) -> list[str]:
    return [el.text.strip() for el in root.iter() if isinstance(el.tag, str)
            and etree.QName(el).localname == "loc" and el.text and el.text.strip()]


def fetch_sitemap_urls(client: SafeClient, origin: str, robots: Robots) -> tuple[list[str], dict]:
    """Page URLs from robots.txt Sitemap lines, else /sitemap.xml. Follows a sitemap index a little way."""
    info: dict = {"sources": [], "found": False, "url_count": 0, "errors": [], "children_read": 0,
                  "complete": True, "fetched_at": now_iso()}
    queue = list(OrderedDict.fromkeys(robots.sitemaps or [origin + "/sitemap.xml"]))
    pages: list[str] = []
    children = 0
    while queue and len(pages) < _MAX_SITEMAP_URLS:
        sm_url = queue.pop(0)
        if not robots.can_fetch(config.CRAWLER_TOKEN, sm_url) or not html_text.same_site(sm_url, origin):
            info["errors"].append(f"{sm_url}: skipped (robots or off-site)")
            continue
        try:
            res = client.get(sm_url)
        except Exception as exc:  # noqa: BLE001 - recorded as evidence, crawl continues
            info["errors"].append(f"{sm_url}: {type(exc).__name__}")
            continue
        info["sources"].append({"url": sm_url, "status": res.status})
        if res.status != 200 or not res.content:
            continue
        try:
            root = _xml_root(res)
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"{sm_url}: not parseable XML ({type(exc).__name__})")
            continue
        if root is None:
            info["errors"].append(f"{sm_url}: empty or not XML")
            continue
        info["found"] = True
        kind = etree.QName(root).localname.lower()
        locs = _locs(root)
        if kind == "sitemapindex":
            for child in locs:
                if children < config.MAX_CHILD_SITEMAPS:
                    queue.append(child)
                    children += 1
                else:
                    info["complete"] = False  # child sitemaps left unread
        else:
            pages.extend(locs)
    if queue or len(pages) >= _MAX_SITEMAP_URLS:
        info["complete"] = False
    info["children_read"] = children
    pages = list(OrderedDict.fromkeys(pages))[:_MAX_SITEMAP_URLS]
    info["url_count"] = len(pages)
    return pages, info


# Selection -------------------------------------------------------------------------

def select_pages(
    home: str, candidates: list[tuple[str, str]], robots: Robots, limit: int
) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
    """Order up to `limit` pages: home first, one of each page type found, then round-robin by type.

    candidates are (url, discovered_via) in priority order (home links before sitemap).
    The crawler asks for more than it needs, so redirects and duplicates do not leave it short.
    """
    skipped: list[dict[str, str]] = []
    seen: OrderedDict[str, list[str]] = OrderedDict()
    rejected: set[str] = set()  # each skipped URL is reported once
    for url, via in candidates:
        if not html_text.looks_like_page(url) or not html_text.same_site(url, home):
            continue
        url = html_text.normalise_url(url)
        if url in rejected:
            continue
        if url in seen:
            if via not in seen[url]:
                seen[url].append(via)
            continue
        if len(seen) >= config.MAX_CANDIDATE_URLS:
            break
        reason = None
        if _UTILITY_PATH.search(urlsplit(url).path):
            reason = "utility page (search, cart or account), not content"
        elif not robots.can_fetch(config.CRAWLER_TOKEN, url):
            reason = "disallowed by robots.txt for our crawler"
        if reason:
            rejected.add(url)
            skipped.append({"url": url, "reason": reason})
            continue
        seen[url] = [via]

    buckets: dict[str, list[str]] = {t: [] for t in _TYPE_PRIORITY}
    for url in seen:
        if url == home:
            continue
        ptype = page_types.guess_from_url(url)
        if ptype == "home":
            # /en.html, /index.html ...: the same home page again, often with per-request
            # tokens that defeat the content-hash check. One home page is enough.
            skipped.append({"url": url, "reason": f"another URL for the home page {home}"})
            continue
        buckets[ptype].append(url)

    chosen: list[str] = [home] if robots.can_fetch(config.CRAWLER_TOKEN, home) else []
    while len(chosen) < limit and any(buckets.values()):
        for ptype in _TYPE_PRIORITY:
            if buckets[ptype] and len(chosen) < limit:
                chosen.append(buckets[ptype].pop(0))
    return [(u, ",".join(seen.get(u, ["start"]))) for u in chosen], skipped


# Fetching ----------------------------------------------------------------------------

def _build_page(index: int, url: str, via: str, raw: FetchResult | None, error: str | None) -> Page:
    page = Page(
        index=index,
        url=url,
        final_url=raw.final_url if raw else url,
        status=raw.status if raw else None,
        content_type=raw.content_type if raw else None,
        headers=raw.headers if raw else {},
        page_hash=("sha256:" + hashlib.sha256(raw.content).hexdigest()) if raw else None,
        fetched_at=now_iso(),
        discovered_via=[v for v in via.split(",") if v in ("start", "home", "sitemap")],
    )
    if error:
        page.notes.append(error)
    if raw and raw.truncated:
        page.notes.append(f"response truncated at {config.MAX_RESPONSE_BYTES} bytes")
    if raw and raw.is_html:
        page.raw_html = raw.text
        page.raw_text = html_text.visible_text(raw.text)
        page.title = html_text.title_of(raw.text)
    return page


def _render_into(page: Page, browser: LockedBrowser, client: SafeClient) -> None:
    client.limiter.wait(host_of(page.final_url))  # the browser's page fetch obeys the same 1/second limit
    rr = browser.render(page.final_url)
    page.render_status = rr.status
    if rr.error:
        page.render_error = rr.error
        return
    if not html_text.same_site(rr.final_url, page.final_url):
        page.render_error = f"rendered page redirected off-site to {rr.final_url}"
        return
    page.rendered_html = rr.html
    page.rendered_text = html_text.normalise_whitespace(rr.text or "")
    page.img_alts = [ImgAlt(**a) for a in rr.img_alts]
    if not page.title and rr.html:
        page.title = html_text.title_of(rr.html)


def _type_page(page: Page) -> None:
    objects, errors = [], []
    seen: set[str] = set()
    for html in (page.raw_html, page.rendered_html or ""):
        objs, errs = html_text.extract_jsonld(html)
        for o in objs:
            key = repr(o)
            if key not in seen:
                seen.add(key)
                objects.append(o)
        errors.extend(e for e in errs if e not in errors)
    page.jsonld, page.jsonld_errors = objects, errors
    page.jsonld_types = html_text.jsonld_types(objects)
    html = page.rendered_html or page.raw_html
    if page_types.is_home(page.url):
        # We asked for the home page: it stays home even when it redirects to /international,
        # /en-gb/ or /store, which the URL rules would not recognise.
        page.page_type = "home"
        return
    page.page_type = page_types.classify(
        page.final_url,
        html_text.jsonld_main_types(objects),
        html_text.meta_content(html, "og:type") if html else None,
        [t for _, t in html_text.headings(html)[:5]] if html else None,
    )


def crawl(
    start_url: str,
    max_pages: int,
    client: SafeClient,
    browser: LockedBrowser,
    on_event: EventSink | None = None,
) -> CrawlResult:
    emit = on_event or (lambda e: None)
    start_url = normalise_start(start_url)
    origin = origin_of(start_url)
    home = html_text.normalise_url(origin + "/")

    emit({"stage": "crawl", "pages_fetched": 0, "message": f"reading {origin}/robots.txt"})
    robots = fetch_robots(client, origin)
    if robots.mode == "disallow_all":
        emit({"stage": "crawl", "pages_fetched": 0,
              "message": "robots.txt unreachable (5xx or no response): RFC 9309 says treat the site as disallowed"})
        return CrawlResult(start_url, origin, [], robots, {"found": False, "errors": ["robots unreachable"]})

    emit({"stage": "crawl", "pages_fetched": 0, "message": "reading sitemap"})
    sitemap_urls, sitemap_info = fetch_sitemap_urls(client, origin, robots)

    # Home page first: it is both a page to audit and the source of links.
    pages: list[Page] = []
    skipped: list[dict[str, str]] = []
    home_links: list[str] = []
    if robots.can_fetch(config.CRAWLER_TOKEN, home):
        home_raw, err = _safe_get(client, home)
        home_page = _build_page(0, home, "start", home_raw, err)
        if home_raw and home_raw.is_html:
            home_links = html_text.extract_links(home_raw.text, home_raw.final_url)
    else:
        home_page = None
        skipped.append({"url": home, "reason": "disallowed by robots.txt for our crawler"})

    candidates = [(start_url, "start")] + [(u, "home") for u in home_links] + [(u, "sitemap") for u in sitemap_urls]
    chosen, sel_skipped = select_pages(home, candidates, robots, max_pages * 2)
    skipped.extend(sel_skipped)

    seen_final: set[str] = set()
    seen_hashes: dict[str, str] = {}
    for i, (url, via) in enumerate(chosen):
        if len(pages) >= max_pages:
            break
        if url == home and home_page is not None:
            page = home_page
            page.discovered_via = ["start"]
        else:
            raw, err = _safe_get(client, url)
            page = _build_page(i, url, via, raw, err)
        page.index = len(pages)

        final = html_text.normalise_url(page.final_url)
        if not html_text.same_site(final, origin):
            skipped.append({"url": url, "reason": f"redirects off-site to {page.final_url}"})
            continue
        if final in seen_final:
            skipped.append({"url": url, "reason": f"duplicate of {final} after redirects"})
            continue
        if page.page_hash and page.page_hash in seen_hashes:
            skipped.append({"url": url, "reason": f"same content as {seen_hashes[page.page_hash]}"})
            continue
        seen_final.add(final)
        if page.page_hash:
            seen_hashes[page.page_hash] = page.final_url

        if page.raw_html and page.status is not None and page.status < 400:
            _render_into(page, browser, client)
        elif page.status is not None and page.status >= 400:
            page.notes.append(f"HTTP {page.status}: not rendered")
        elif page.status is not None:
            page.notes.append(f"not HTML ({page.content_type}): not rendered")
        _type_page(page)
        pages.append(page)
        emit({"stage": "crawl", "pages_fetched": len(pages),
              "message": f"{page.status} {page.page_type:<8} {page.final_url}"})

    return CrawlResult(start_url, origin, pages, robots, sitemap_info, skipped,
                       candidates_seen=len(candidates), sitemap_urls=sitemap_urls)


def fetch_page(url: str, index: int, client: SafeClient, browser: LockedBrowser) -> Page:
    """One page, fetched and rendered exactly as the crawl does it (used by --recheck)."""
    raw, err = _safe_get(client, url)
    page = _build_page(index, url, "start", raw, err)
    if page.raw_html and page.status is not None and page.status < 400:
        _render_into(page, browser, client)
    elif page.status is not None and page.status >= 400:
        page.notes.append(f"HTTP {page.status}: not rendered")
    _type_page(page)
    return page


def _safe_get(client: SafeClient, url: str) -> tuple[FetchResult | None, str | None]:
    try:
        return client.get(url), None
    except TooManyRedirects as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 - network failures become page notes, not crashes
        return None, f"fetch failed: {type(exc).__name__}: {str(exc)[:200]}"
