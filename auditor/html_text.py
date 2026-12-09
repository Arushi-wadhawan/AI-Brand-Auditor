"""Pure HTML helpers: visible text, links, JSON-LD, URL normalisation. No network."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

_HIDDEN_TAGS = ("script", "style", "noscript", "template", "svg", "head")
_TRACKING_PARAMS = re.compile(r"^(utm_.*|gclid|fbclid|msclkid|mc_cid|mc_eid|_ga|ref)$", re.I)
SKIP_EXTENSIONS = (
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".avif",
    ".zip", ".gz", ".rar", ".7z", ".mp4", ".mp3", ".mov", ".webm", ".wav",
    ".css", ".js", ".json", ".xml", ".txt", ".woff", ".woff2", ".ttf",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".exe", ".dmg", ".apk",
)


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


def normalise_whitespace(text: str) -> str:
    lines = (re.sub(r"[ \t ]+", " ", ln).strip() for ln in (text or "").splitlines())
    return "\n".join(ln for ln in lines if ln)


def visible_text(html: str) -> str:
    """Text a reader would see in the HTML as served, without running scripts."""
    soup = soup_of(html)
    for tag in soup(_HIDDEN_TAGS):
        tag.decompose()
    return normalise_whitespace(soup.get_text("\n"))


def title_of(html: str) -> str | None:
    t = soup_of(html).title
    return t.get_text(strip=True) if t else None


def headings(html: str) -> list[tuple[int, str]]:
    soup = soup_of(html)
    return [(int(h.name[1]), h.get_text(" ", strip=True)) for h in soup.find_all(re.compile(r"^h[1-6]$"))]


def meta_content(html: str, key: str) -> str | None:
    soup = soup_of(html)
    tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
    return tag.get("content") if tag and tag.get("content") else None


def extract_links(html: str, base_url: str) -> list[str]:
    soup = soup_of(html)
    base_tag = soup.find("base", href=True)
    base = urljoin(base_url, base_tag["href"]) if base_tag else base_url
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        out.append(urljoin(base, href))
    return out


def canonicals_in(html: str, base_url: str) -> list[str]:
    """Absolute URLs of every <link rel="canonical"> in the HTML."""
    out = []
    for link in soup_of(html).find_all("link", href=True):
        rel = link.get("rel") or []
        rels = rel if isinstance(rel, list) else str(rel).split()
        if any(r.lower() == "canonical" for r in rels):
            out.append(urljoin(base_url, link["href"].strip()))
    return out


def extract_jsonld(html: str) -> tuple[list[Any], list[str]]:
    """Parsed JSON-LD blocks and parse errors (kept as evidence for the Day 3 check)."""
    objects: list[Any] = []
    errors: list[str] = []
    for script in soup_of(html).find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            objects.append(json.loads(raw))
        except json.JSONDecodeError as exc:
            errors.append(f"{exc.msg} at line {exc.lineno} col {exc.colno}: {raw.strip()[:120]}")
    return objects, errors


def jsonld_main_types(objects: list[Any]) -> list[str]:
    """@type of the top-level items (and @graph items): what the page itself is.

    Nested types describe something else: an article's paywall markup says
    isPartOf {"@type": ["CreativeWork", "Product"]}, which does not make it a product page.
    """
    found: list[str] = []

    def add(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                add(item)
        elif isinstance(node, dict):
            if "@graph" in node:
                add(node["@graph"])
            t = node.get("@type")
            for v in t if isinstance(t, list) else [t]:
                if isinstance(v, str) and v not in found:
                    found.append(v)

    add(objects)
    return found


def jsonld_types(objects: list[Any]) -> list[str]:
    """Every @type at any depth (Offer, Rating, Person ...)."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            t = node.get("@type")
            for v in t if isinstance(t, list) else [t]:
                if isinstance(v, str) and v not in found:
                    found.append(v)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(objects)
    return found


def normalise_url(url: str) -> str:
    """Lower-case scheme and host, drop fragment, default port and tracking parameters."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_PARAMS.match(k)])
    return urlunsplit((scheme, host, parts.path or "/", query, ""))


def site_key(url: str) -> str:
    """Host without a leading 'www.' so example.com and www.example.com count as one site."""
    host = urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def same_site(url: str, other: str) -> bool:
    return site_key(url) == site_key(other)


def looks_like_page(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and not parts.path.lower().endswith(SKIP_EXTENSIONS)
