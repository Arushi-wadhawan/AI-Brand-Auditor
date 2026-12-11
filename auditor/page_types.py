"""Page type from URL, JSON-LD, Open Graph and headings. Decides which checks apply later.

Order of evidence: home path > JSON-LD type > og:type > URL path > FAQPage JSON-LD > headings > 'other'.
Written for page types, not for any one site.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# Listing types come first: a category page often embeds Product items in an ItemList.
# FAQPage is not here: sites add FAQ blocks to product and category pages, so it only
# decides the type when the URL says nothing (checked after the URL rules).
_JSONLD_MAP = [
    ({"collectionpage", "itemlist", "offercatalog"}, "category"),
    ({"product", "productgroup"}, "product"),
    ({"blogposting", "article", "newsarticle", "techarticle"}, "blog"),
    ({"aboutpage", "contactpage"}, "about"),
]
_LOCALE = r"[a-z]{2}(?:[-_][a-z]{2})?"
_LOCALE_HOME = re.compile(rf"^/{_LOCALE}(?:/{_LOCALE})?(\.html?|/|/index\.html?|/home(\.html?)?)?$")
_LOCALE_SECTION = re.compile(rf"^((?:/{_LOCALE}){{1,2}})(?=/|$)")

_PATH_RULES = [
    (re.compile(r"(^|/)(pricing|plans|prices?|subscriptions?|tariffs?)(/|$)"), "pricing"),
    (re.compile(r"(^|/)(faqs?|frequently-asked-questions|help-?cent(er|re)|support/faq)(/|$)"), "faq"),
    (re.compile(r"(^|/)(about(-us)?|contact(-us|-form|-page)?|company|our-story|who-we-are|team|careers)(/|$)"), "about"),
    (re.compile(r"(^|/)(blogs?|news|articles?|insights|stories|journal|posts?|resources|guides?)(/|$)"), "blog"),
    # A product slug after a product-ish segment: /products/x, /product/x, /p/x, /dp/x, /item/x
    (re.compile(r"(^|/)(products?|p|dp|items?|shop)/[^/]+"), "product"),
    (re.compile(r"(^|/)(products|shop|collections?|categor(y|ies)|catalog(ue)?|c|store)(/|$)"), "category"),
]

_BLOG_PATH = next(rx for rx, ptype in _PATH_RULES if ptype == "blog")

_HEADING_RULES = [
    (re.compile(r"frequently asked|\bfaqs?\b", re.I), "faq"),
    (re.compile(r"\b(pricing|our plans|choose (a|your) plan)\b", re.I), "pricing"),
    (re.compile(r"\babout us\b|\bour story\b|\bcontact us\b", re.I), "about"),
]


def _path(url: str) -> str:
    return (urlsplit(url).path or "/").lower()


def locale_section(url: str) -> str:
    """'/in/en' for https://s.test/in/en/men: the country or language section a URL is in, or ''."""
    match = _LOCALE_SECTION.match(_path(url))
    return match.group(1) if match else ""


def is_home(url: str) -> bool:
    path = _path(url)
    return path.rstrip("/") in ("", "/index.html", "/index.php", "/home") or bool(_LOCALE_HOME.match(path))


def guess_from_url(url: str) -> str:
    """Cheap guess used to pick a varied set of pages before fetching them."""
    if is_home(url):
        return "home"
    path = _path(url)
    if path.endswith(".html"):
        path = path[:-5]
    for rx, ptype in _PATH_RULES:
        if rx.search(path):
            return ptype
    return "other"


def classify(
    url: str,
    jsonld_types: list[str] | None = None,
    og_type: str | None = None,
    heading_texts: list[str] | None = None,
) -> str:
    if is_home(url):
        return "home"
    types = {t.lower() for t in (jsonld_types or [])}
    for names, ptype in _JSONLD_MAP:
        if types & names:
            return ptype
    og = (og_type or "").lower()
    if og in ("product", "og:product", "product.item"):
        return "product"
    guess = guess_from_url(url)
    if og == "article" and (guess == "other" or _BLOG_PATH.search(_path(url))):
        # Many CMS plugins put og:type=article on every page, so a URL that clearly names
        # another type (/pricing, /contact) wins over it.
        return "blog"
    if guess != "other":
        return guess
    if "faqpage" in types:
        return "faq"
    for text in heading_texts or []:
        for rx, ptype in _HEADING_RULES:
            if rx.search(text):
                return ptype
    return "other"
