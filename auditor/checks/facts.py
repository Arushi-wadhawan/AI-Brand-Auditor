"""facts_in_text and facts_numeric: one implementation, one finding type (plan 5.4).

On product and pricing pages, an assistant can only quote a price that is in the page
text. A price that lives only in structured data, a meta tag or an image is reported
with where it was found; one found only in an image is marked heuristic, since code
cannot read images and the alt text or file name may not match the picture.

Specifications with units (1.5 l, 200 g, 128 GB ...) are recorded as observations; the
finding is raised on the price, the fact buyers ask an assistant about most.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from auditor import html_text
from auditor.checks import jsonld_util as J
from auditor.checks.base import CheckContext, new_finding, ok_pages, text_of
from auditor.models import Finding

_CODES = r"INR|USD|EUR|GBP|AUD|CAD|SGD|AED|JPY|CHF|NZD|ZAR|HKD|SEK|NOK|DKK|MYR|THB|IDR|PHP|BRL|MXN|SAR|QAR"
_SYMBOLS = r"₹|\$|€|£|¥|₩|₽|₺|₫|฿|R\$|US\$|A\$|C\$|S\$|NZ\$|HK\$"
_NUMBER = r"\d{1,3}(?:[,.\s ]\d{2,3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
PRICE_RE = re.compile(
    rf"(?:(?:{_SYMBOLS})|(?<![A-Za-z])(?:Rs\.?|{_CODES})(?![A-Za-z]))\s?(?:{_NUMBER})"
    rf"|(?:{_NUMBER})\s?(?:€|£|₹|(?<![A-Za-z])(?:{_CODES}|/-)(?![A-Za-z]))",
)
_UNITS = (r"ml|mL|cl|litres?|liters?|l|L|kg|g|mg|lbs?|oz|fl\.? ?oz|cm|mm|m²|sq\.? ?ft|inch(?:es)?|in\.|\"|ft|"
          r"GB|TB|MB|mAh|Wh|kWh|W|kW|V|Hz|GHz|MHz|MP|°C|°F|cal|kcal|tablets|capsules|pcs|pieces|pack")
SPEC_RE = re.compile(rf"(?<![\w.])\d+(?:[.,]\d+)?\s?(?:{_UNITS})(?![A-Za-z])")

_PRICE_META = ("og:price:amount", "product:price:amount", "twitter:data1")


def prices_in(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip() for m in PRICE_RE.finditer(text or "")))[:5]


def specs_in(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip() for m in SPEC_RE.finditer(text or "")))[:5]


def _price_elsewhere(page) -> tuple[str | None, str | None, bool]:
    """(where, value, heuristic) for a price that is on the page but not in its text."""
    offers = J.offer_prices(page.jsonld)
    if offers:
        o = offers[0]
        return "structured data (JSON-LD Offer)", f"{o['price']} {o.get('currency') or ''}".strip(), False
    html = page.rendered_html or page.raw_html
    for key in _PRICE_META:
        value = html_text.meta_content(html, key) if html else None
        if value and (key != "twitter:data1" or prices_in(value)):
            return f"meta tag {key}", value, False
    for img in page.img_alts:
        found = prices_in(img.alt)
        if found:
            return "image alt text", f"{found[0]} (alt=\"{img.alt[:80]}\", src={img.src[-80:]})", True
    for img in page.img_alts:
        name = unquote(urlsplit(img.src).path.rsplit("/", 1)[-1]).lower()
        if re.search(r"price|pricing|rate-?card|tariff", name):
            return "image file name", img.src[-120:], True
    return None, None, False


def facts_in_text(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ok_pages(ctx):
        if page.page_type not in ("product", "pricing"):
            continue
        text = text_of(page)
        prices = prices_in(text)
        if prices:
            continue
        where, value, heuristic = _price_elsewhere(page)
        if where:
            evidence = f"No price in the page text; a price is only in {where}: {value}"
        else:
            evidence = f"No price in the page text, structured data, meta tags or image alt text of this {page.page_type} page"
        findings.append(new_finding(
            "facts_in_text", page.final_url, evidence,
            {"page_type": page.page_type, "price_found_in": where, "price_value": value,
             "specs_in_text": specs_in(text), "text_words": len(text.split())},
            fetched_at=page.fetched_at, page_hash=page.page_hash, heuristic=heuristic,
        ))
    return findings


# Same implementation: running either name runs the one check, so one problem gives one finding.
facts_numeric = facts_in_text
