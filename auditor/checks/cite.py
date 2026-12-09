"""Cite checks: would an AI system trust and attribute what a page says?

canonical       one canonical URL, pointing to this page or a working page of the same site
author_date     articles name an author or organisation and carry a date
entity_details  the brand's Organization data has a name, an address and sameAs profiles

facts_numeric lives in facts.py, shared with facts_in_text (plan 5.4).
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from auditor import config, html_text, page_types
from auditor.checks import jsonld_util as J
from auditor.checks.base import (CheckContext, html_of, is_listing_page, new_finding, ok_pages, same_text,
                                 text_of)
from auditor.models import Finding, Page

# --- canonical --------------------------------------------------------------------------------

_LINK_HEADER_CANONICAL = re.compile(r"<([^>]+)>\s*;[^,]*rel=\"?canonical\"?", re.I)


canonicals_in = html_text.canonicals_in


def _key(url: str) -> tuple[str, str, str]:
    """(scheme, host, path) with the trailing slash dropped; the query is compared separately."""
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/") or "/"


def canonical_problem(page_url: str, target: str, pages_by_key: dict, robots, *, is_home: bool = False,
                      same_as_home: bool = False) -> str | None:
    """Why a canonical target is a problem, or None if it is fine."""
    page_k, target_k = _key(page_url), _key(target)
    if target_k == page_k:
        return None  # itself (a dropped query string, e.g. ?variant=3 -> base page, is intended)
    if not html_text.same_site(target, page_url):
        return f"points to another site ({urlsplit(target).netloc})"
    if target_k[0] != page_k[0]:
        return f"points to the {target_k[0]} version of the URL"
    if target_k[1] != page_k[1]:
        return f"points to another host name ({target_k[1]} instead of {page_k[1]})"
    if page_types.is_home(target) and not (is_home or same_as_home or page_types.is_home(page_url)):
        return "points to the home page, so this page asks not to be indexed on its own"
    crawled = pages_by_key.get(target_k)
    if crawled is not None and (crawled.status or 0) >= 400:
        return f"points to a page that returns HTTP {crawled.status}"
    if not robots.can_fetch(config.CRAWLER_TOKEN, target):
        return "points to a page robots.txt disallows"
    return None  # another working page of the same site: a deliberate consolidation


def canonical(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    pages_by_key = {_key(p.final_url): p for p in ctx.pages}
    home = next((p for p in ctx.pages if p.page_type == "home"), None)
    for page in ok_pages(ctx):
        issues: list[str] = []
        raw = canonicals_in(page.raw_html, page.final_url)
        header = _LINK_HEADER_CANONICAL.findall(page.headers.get("link", ""))
        found = list(dict.fromkeys(raw + [urljoin(page.final_url, h) for h in header]))
        where = "HTML as served" if raw else ("Link header" if header else None)
        if not found:
            rendered = canonicals_in(page.rendered_html or "", page.final_url)
            if rendered:
                found, where = rendered, "rendered only"
                issues.append("canonical is added by JavaScript only; crawlers that do not run scripts miss it")
            else:
                issues.append("no canonical URL")
        if len(found) > 1:
            issues.append(f"{len(found)} different canonical URLs: " + ", ".join(found[:3]))
        elif found:
            problem = canonical_problem(page.final_url, found[0], pages_by_key, ctx.robots,
                                        is_home=page.page_type == "home",
                                        same_as_home=home is not None and same_text(page, home))
            if problem:
                issues.append(f"canonical {found[0]} {problem}")
        if not issues:
            continue
        findings.append(new_finding(
            "canonical", page.final_url, "; ".join(issues),
            {"issues": issues, "canonicals": found[:5], "found_in": where, "page_type": page.page_type},
            fetched_at=page.fetched_at, page_hash=page.page_hash,
        ))
    return findings


# --- author_date ------------------------------------------------------------------------------

_AUTHOR_META = ("author", "article:author", "dc.creator", "parsely-author", "sailthru.author")
_DATE_META = ("article:published_time", "article:modified_time", "og:updated_time", "date",
              "dc.date", "dcterms.modified", "dcterms.created", "pubdate", "parsely-pub-date")
_BYLINE = re.compile(r"(?:^|\n|\s)(?:by|written by|words by|author:?|posted by)\s+[A-Z][\w.'’-]+", re.I)
_MONTHS = r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
_DATE_TEXT = re.compile(
    rf"\b(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\.?,?\s+\d{{4}}"
    rf"|(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
    rf"|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{4}})\b",
    re.I,
)


def _author_sources(page: Page, html: str, soup) -> list[str]:
    found = []
    for node in J.find(page.jsonld, J.ARTICLE_TYPES):
        if J.has_value(node.get("author")):
            found.append("JSON-LD author")
        if J.has_value(node.get("publisher")):
            found.append("JSON-LD publisher")
    for key in _AUTHOR_META:
        if html_text.meta_content(html, key):
            found.append(f"meta {key}")
    if soup.find(attrs={"rel": "author"}) or soup.find(attrs={"itemprop": "author"}):
        found.append("author link or itemprop")
    if soup.find(class_=re.compile(r"(^|[-_ ])(author|byline)([-_ ]|$)", re.I)):
        found.append("author/byline element")
    if _BYLINE.search(text_of(page)[:3000]):
        found.append("byline in text")
    return list(dict.fromkeys(found))


def _date_sources(page: Page, html: str, soup) -> list[str]:
    found = []
    for node in J.find(page.jsonld, J.ARTICLE_TYPES):
        if J.has_value(node.get("datePublished")) or J.has_value(node.get("dateModified")):
            found.append("JSON-LD datePublished/dateModified")
    for key in _DATE_META:
        if html_text.meta_content(html, key):
            found.append(f"meta {key}")
    if soup.find("time"):
        found.append("<time> element")
    if _DATE_TEXT.search(text_of(page)[:5000]):
        found.append("date in text")
    return list(dict.fromkeys(found))


def _is_article(page: Page) -> bool:
    """One article: typed blog and not an index, or a page whose own JSON-LD type is an article.

    Top-level types only: a home page listing BlogPosting items is not an article.
    """
    if page.page_type in ("home", "category"):
        return False
    top = {t.lower() for t in html_text.jsonld_main_types(page.jsonld)}
    if top & J.ARTICLE_TYPES:
        return True
    return page.page_type == "blog" and not is_listing_page(page)


def author_date(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ok_pages(ctx):
        if not _is_article(page):
            continue
        html = html_of(page)
        soup = html_text.soup_of(html)
        authors, dates = _author_sources(page, html, soup), _date_sources(page, html, soup)
        missing = [name for name, src in (("an author or organisation", authors), ("a date", dates)) if not src]
        if not missing:
            continue
        lacks = " and ".join({"an author or organisation": "names no author or organisation",
                              "a date": "shows no date"}[m] for m in missing)
        findings.append(new_finding(
            "author_date", page.final_url,
            f"Article page {lacks} in its text, meta tags or JSON-LD",
            {"missing": missing, "author_found_in": authors, "date_found_in": dates, "page_type": page.page_type},
            fetched_at=page.fetched_at, page_hash=page.page_hash,
        ))
    return findings


# --- entity_details ---------------------------------------------------------------------------

_SOCIAL_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "youtube.com",
                 "tiktok.com", "pinterest.com", "wikipedia.org", "wikidata.org", "threads.net", "github.com")


def _social_links(html: str, base: str) -> list[str]:
    out = []
    for url in html_text.extract_links(html, base):
        host = urlsplit(url).netloc.lower().removeprefix("www.")
        if any(host == h or host.endswith("." + h) for h in _SOCIAL_HOSTS):
            out.append(url)
    return list(dict.fromkeys(out))[:10]


def _address(node: dict) -> bool:
    if J.has_value(node.get("address")):
        return True
    return any(isinstance(loc, dict) and J.has_value(loc.get("address")) for loc in J.as_list(node.get("location")))


def entity_details(ctx: CheckContext) -> list[Finding]:
    """Site level: one finding at most, on the home page."""
    pages = ok_pages(ctx)
    if not pages:
        return []
    home = next((p for p in pages if p.page_type == "home"), pages[0])
    orgs: list[tuple[str, dict]] = [(p.final_url, n) for p in pages for n in J.find(p.jsonld, org=True)]
    have = {
        "name": [u for u, n in orgs if J.has_value(n.get("name"))],
        "address": [u for u, n in orgs if _address(n)],
        "sameAs": [u for u, n in orgs if J.has_value(n.get("sameAs"))],
    }
    missing = [k for k, where in have.items() if not where]
    if not missing:
        return []
    social = _social_links(html_of(home), home.final_url)
    if not orgs:
        evidence = "No Organization JSON-LD on any crawled page, so there is no machine-readable name, address or sameAs"
    else:
        evidence = (f"Organization JSON-LD (on {orgs[0][0]}) has no {', no '.join(missing)}"
                    f" across all {len(pages)} crawled pages")
    if "sameAs" in missing and social:
        evidence += f"; the page already links to {len(social)} profile(s), e.g. {social[0]}"
    return [new_finding(
        "entity_details", home.final_url, evidence,
        {"missing": missing, "organization_found_on": sorted({u for u, _ in orgs})[:10],
         "found_in": {k: v[:3] for k, v in have.items()}, "social_links_on_home": social,
         "pages_checked": len(pages)},
        fetched_at=home.fetched_at, page_hash=home.page_hash,
    )]
