"""What every check receives, and how findings are built and numbered."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urlsplit
from typing import Any

from auditor import config
from auditor.finding_types import type_for
from auditor.models import Finding, Page, RunLog
from auditor.robots import Robots
from auditor.safe_client import SafeClient

_EVIDENCE_MAX = 500


@dataclass
class CheckContext:
    origin: str
    pages: list[Page]
    robots: Robots
    sitemap: dict
    sitemap_urls: list[str]
    run_log: RunLog
    client: SafeClient | None = None  # None when re-reading a saved run: network checks are skipped

    def live_pages(self) -> list[Page]:
        """Pages that answered 2xx/3xx with HTML: the public pages checks look at."""
        return [p for p in self.pages if p.status is not None and p.status < 400 and p.raw_html]

    def key_pages(self, limit: int = config.MAX_AGENT_KEY_PAGES) -> list[Page]:
        """Home, the first product (else pricing) page, and about/contact; filled up from other pages.

        Only pages our own crawler got with status 200 and text, so they serve as a baseline.
        """
        ok = [p for p in self.live_pages() if p.status == 200 and p.raw_text]
        chosen: list[Page] = []
        for wanted in (("home",), ("product", "pricing"), ("about",)):
            for ptype in wanted:
                match = next((p for p in ok if p.page_type == ptype and p not in chosen), None)
                if match:
                    chosen.append(match)
                    break
        for p in ok:
            if len(chosen) >= limit:
                break
            if p not in chosen:
                chosen.append(p)
        return chosen[:limit]


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def new_finding(
    check: str,
    url: str,
    evidence: str,
    observed: dict[str, Any],
    *,
    fetched_at: str | None,
    page_hash: str | None = None,
    severity: int | None = None,
    heuristic: bool = False,
) -> Finding:
    """Build a finding; type, area, severity and effort come from finding_types unless overridden."""
    ft = type_for(check)
    evidence = evidence if len(evidence) <= _EVIDENCE_MAX else evidence[: _EVIDENCE_MAX - 1] + "…"
    return Finding(
        finding_id="",  # assigned once all checks have run
        source=ft.source,
        check=check,
        finding_type=ft.name,
        area=ft.area,
        url=url,
        evidence=evidence,
        observed=observed,
        fetched_at=fetched_at or "",
        page_hash=page_hash,
        severity=severity or ft.severity,
        effort=ft.effort,
        heuristic=heuristic,
    )


def assign_ids(findings: list[Finding]) -> list[Finding]:
    """<area>-<nnn>, numbered in run order, unique within the run."""
    counters: dict[str, int] = {}
    for f in findings:
        counters[f.area] = counters.get(f.area, 0) + 1
        f.finding_id = f"{f.area}-{counters[f.area]:03d}"
    return findings


def html_of(page: Page) -> str:
    """The page as a browser shows it (rendered), else as served."""
    return page.rendered_html or page.raw_html or ""


def text_of(page: Page) -> str:
    return page.rendered_text if page.rendered_text is not None else page.raw_text


def ok_pages(ctx: CheckContext) -> list[Page]:
    """Status 200 HTML pages: the content pages the Understand and Cite checks judge."""
    return [p for p in ctx.live_pages() if p.status == 200]


_WORD = re.compile(r"\w+", re.UNICODE)


def same_text(a: Page, b: Page, threshold: float = 0.9) -> bool:
    """Two URLs serving the same page (e.g. /homepage and /): their words overlap almost fully."""
    wa = Counter(w.lower() for w in _WORD.findall(text_of(a)))
    wb = Counter(w.lower() for w in _WORD.findall(text_of(b)))
    if not wa or not wb:
        return False
    common = sum((wa & wb).values())
    return min(common / sum(wa.values()), common / sum(wb.values())) >= threshold


def canonical_elsewhere(page: Page) -> str | None:
    """The canonical URL the page declares, if it is a different URL (scheme, host or path)."""
    from auditor import html_text

    found = html_text.canonicals_in(page.raw_html, page.final_url)
    if len(found) != 1:
        return None

    def key(u: str) -> tuple[str, str, str]:
        parts = urlsplit(u)
        return parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/") or "/"

    return found[0] if key(found[0]) != key(page.final_url) else None


# The page is the root of a blog or news section (/blog, /insights, /blogs/news): an index or
# a landing page. Articles have a slug after it.
_SECTION_ROOT = re.compile(r"/(blogs?|news|articles?|insights|stories|journal|posts?|resources|guides?)/?$", re.I)


def is_listing_page(page: Page) -> bool:
    """A blog index or similar list of entries, not one article.

    Generic signal: the page links to three or more pages one level below its own path
    (/blog -> /blog/a, /blog/b, /blog/c), or its JSON-LD says it is a list.
    """
    from auditor import html_text
    from auditor.checks import jsonld_util

    top = {t.lower() for t in html_text.jsonld_main_types(page.jsonld)}
    if top & jsonld_util.ARTICLE_TYPES:
        return False
    if top & {"blog", "collectionpage", "itemlist"}:
        return True
    if _SECTION_ROOT.search(urlsplit(page.final_url).path.removesuffix(".html")):
        return True
    base = urlsplit(page.final_url).path.rstrip("/") + "/"
    children = {
        urlsplit(u).path.rstrip("/")
        for u in html_text.extract_links(html_of(page), page.final_url)
        if html_text.same_site(u, page.final_url) and urlsplit(u).path.startswith(base)
        and len(urlsplit(u).path.rstrip("/")) > len(base)
    }
    return len(children) >= 3
