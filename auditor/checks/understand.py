"""Understand checks: can an AI system tell what each page is about?

jsonld         the structured data a page type needs is present, parses and has its key properties
meta_headings  one title, one meta description, one H1, headings without skipped levels
page_type      records the page-type counts (raises nothing; the crawler assigns the types)

facts_in_text lives in facts.py, shared with facts_numeric (plan 5.4).
"""

from __future__ import annotations

import re
from collections import Counter

from auditor import html_text
from auditor.checks import jsonld_util as J
from auditor.checks.base import CheckContext, html_of, is_listing_page, new_finding, ok_pages
from auditor.models import Finding, Page

# --- jsonld --------------------------------------------------------------------------------

# Page type -> (label, how to find it, required properties). Only the types where the
# structured data says something an assistant needs: who the brand is, what a product
# costs, who wrote an article and when, and the questions a FAQ page answers.
_REQUIRED = {
    "home": ("Organization", {"org": True}, ("name", "url")),
    "product": ("Product", {"wanted": J.PRODUCT_TYPES}, ("name", "offers")),
    "blog": ("Article", {"wanted": J.ARTICLE_TYPES}, ("headline", "datePublished", "author")),
    "faq": ("FAQPage", {"wanted": J.FAQ_TYPES}, ("mainEntity",)),
}


def _missing_props(label: str, node: dict) -> list[str]:
    missing = [p for p in _REQUIRED_PROPS[label] if not J.has_value(node.get(p))]
    if label == "Product" and "offers" not in missing:
        # offers must say what it costs: a price (or lowPrice) and a currency
        if not any(o.get("price") and o.get("currency") for o in J.offer_prices(node.get("offers"))):
            missing.append("offers.price/priceCurrency")
    if label == "Product" and "offers" in missing and J.offer_prices(node.get("hasVariant")):
        missing.remove("offers")  # ProductGroup: the prices sit on the variants
    if label == "FAQPage" and "mainEntity" not in missing:
        questions = [q for q in J.as_list(node.get("mainEntity")) if isinstance(q, dict)]
        answered = [q for q in questions if J.has_value(q.get("name"))
                    and isinstance(q.get("acceptedAnswer"), dict) and J.has_value(q["acceptedAnswer"].get("text"))]
        if not answered:
            missing.append("mainEntity Question with name and acceptedAnswer.text")
    return missing


_REQUIRED_PROPS = {label: props for label, _, props in _REQUIRED.values()}


def _best(nodes: list[dict], label: str) -> tuple[dict, list[str]]:
    """The candidate node missing the fewest required properties."""
    scored = [(n, _missing_props(label, n)) for n in nodes]
    return min(scored, key=lambda s: len(s[1]))


def jsonld(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ok_pages(ctx):
        issues: list[str] = []
        observed: dict = {"page_type": page.page_type, "types_found": page.jsonld_types}
        for err in page.jsonld_errors:
            issues.append(f"a JSON-LD block does not parse ({err})")
        observed["parse_errors"] = page.jsonld_errors

        req = _REQUIRED.get(page.page_type)
        if req and not (page.page_type == "blog" and is_listing_page(page)):
            label, how, _ = req
            found = J.find(page.jsonld, **how)
            observed["required_type"] = label
            if not found:
                issues.append(f"no {label} JSON-LD on this {page.page_type} page")
            else:
                node, missing = _best(found, label)
                if missing:
                    issues.append(f"{label} JSON-LD is missing {', '.join(missing)}")
                    observed["missing_properties"] = missing
                raw_objects, _ = html_text.extract_jsonld(page.raw_html)
                if not J.find(raw_objects, **how):
                    issues.append(f"{label} JSON-LD is added by JavaScript; crawlers that do not run "
                                  "scripts never see it")
                    observed["in"] = "rendered only"
        if not issues:
            continue
        observed["issues"] = issues
        findings.append(new_finding("jsonld", page.final_url, "; ".join(issues), observed,
                                    fetched_at=page.fetched_at, page_hash=page.page_hash))
    return findings


# --- meta_headings ----------------------------------------------------------------------------


def _titles(html: str) -> list[str]:
    soup = html_text.soup_of(html)
    return [t.get_text(" ", strip=True) for t in soup.find_all("title") if not t.find_parent("svg")]


def _descriptions(html: str) -> list[str]:
    soup = html_text.soup_of(html)
    metas = soup.find_all("meta", attrs={"name": re.compile(r"^description$", re.I)})
    return [(m.get("content") or "").strip() for m in metas]


def main_headings(html: str) -> list[tuple[int, str]]:
    """Headings inside the page's main content (<main>, else the first <article>), if marked."""
    soup = html_text.soup_of(html)
    root = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.find("article")
    if root is None:
        return []
    return [(int(h.name[1]), h.get_text(" ", strip=True)) for h in root.find_all(re.compile(r"^h[1-6]$"))]


def heading_skips(heads: list[tuple[int, str]]) -> list[str]:
    """Places where the outline jumps more than one level down, e.g. H2 then H4."""
    heads = [(level, text) for level, text in heads if text]  # empty headings carry no outline
    skips = []
    for (prev, prev_text), (level, text) in zip(heads, heads[1:]):
        if level > prev + 1:
            skips.append(f"H{prev} \"{prev_text[:40]}\" is followed by H{level} \"{text[:40]}\"")
    return skips


def meta_headings(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ok_pages(ctx):
        issues: list[str] = []
        raw, shown = page.raw_html, html_of(page)

        # Title and description: as served, since crawlers that skip scripts read only that.
        titles = [t for t in _titles(raw) if t]
        if not titles:
            issues.append("no <title>" + (" in the HTML as served (added by JavaScript)" if _titles(shown) else ""))
        elif len(set(titles)) > 1:
            issues.append(f"{len(titles)} different <title> tags")
        all_descs = _descriptions(raw)
        descs = [d for d in all_descs if d]
        if not descs and all_descs:
            issues.append("meta description is empty")
        elif not descs:
            issues.append("no meta description" + (" in the HTML as served (added by JavaScript)"
                                                     if any(_descriptions(shown)) else ""))
        elif len(set(descs)) > 1:
            issues.append(f"{len(set(descs))} different meta descriptions")

        # Headings: as a reader sees them (rendered). H1s are counted on the whole page;
        # skipped levels only inside <main>/<article> when the page marks one, since
        # sidebars and footers ("Most viewed", "Newsletter") are not the page's outline.
        heads = html_text.headings(shown)
        # Identical H1 texts count once: responsive templates often repeat the heading
        # for mobile and desktop and hide one with CSS, which this HTML-only check cannot see.
        h1s = list(dict.fromkeys(t for level, t in heads if level == 1 and t))
        outline = main_headings(shown) or heads
        if not h1s:
            issues.append("no H1")
        elif len(h1s) > 1:
            issues.append(f"{len(h1s)} different H1s: " + " | ".join(h[:40] for h in h1s[:3]))
        skips = heading_skips(outline)
        if skips:
            issues.append("heading level skipped: " + skips[0] + (f" (+{len(skips) - 1} more)" if len(skips) > 1 else ""))

        if not issues:
            continue
        findings.append(new_finding(
            "meta_headings", page.final_url, "; ".join(issues),
            {"issues": issues, "titles": titles[:3], "meta_descriptions": descs[:3], "h1": h1s[:5],
             "skips": skips[:5], "page_type": page.page_type},
            fetched_at=page.fetched_at, page_hash=page.page_hash,
        ))
    return findings


# --- page_type --------------------------------------------------------------------------------


def page_type(ctx: CheckContext) -> list[Finding]:
    """The crawler types each page; this records the counts so the report can show coverage."""
    ctx.run_log.page_types = dict(Counter(p.page_type for p in ctx.live_pages()))
    return []
