"""Values for the handoff templates, built from a recommendation's findings and the saved pages.

Each finding type has one function returning the $variables its template uses. Values the
site does not state are written as REPLACE: ... so nobody mistakes a guess for a fact.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from auditor import config, html_text
from auditor.checks import jsonld_util as J
from auditor.models import Finding, Page, Recommendation
from auditor.recommend import affected_urls
from auditor.robots import Robots

MAX_BLOCKS = 3  # pages shown with a full fix block; the rest follow the same pattern
DRAFT = "Draft: check the facts before publishing."


@dataclass
class FillContext:
    origin: str
    pages_by_url: dict[str, Page]
    robots: Robots | None
    faq_drafts: dict[str, dict] = field(default_factory=dict)  # question_id -> draft
    brand_draft: str = ""


def _norm(url: str) -> str:
    return html_text.normalise_url(url).rstrip("/")


def _path(url: str) -> str:
    return urlsplit(url).path or "/"


def _page(ctx: FillContext, url: str) -> Page | None:
    return ctx.pages_by_url.get(_norm(url))


def _html(page: Page | None) -> str:
    return (page.rendered_html or page.raw_html or "") if page else ""


def _short(text: str, limit: int = 60) -> str:
    """Text cut at a word boundary, with an ellipsis if cut."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def _bullets(items: list[str], limit: int = 10) -> str:
    shown = [f"- {i}" for i in items[:limit]]
    if len(items) > limit:
        shown.append(f"- and {len(items) - limit} more (see findings.json)")
    return "\n".join(shown) or "- (none)"


def _q(text: str) -> str:
    """A value for a double-quoted shell argument."""
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


def _json_block(obj: dict) -> str:
    return ('<script type="application/ld+json">\n' + json.dumps(obj, indent=2, ensure_ascii=False)
            + "\n</script>")


def _h1(page: Page | None) -> str | None:
    heads = html_text.headings(_html(page)) if page else []
    return next((t for level, t in heads if level == 1 and t.strip()), None)


def _name_of(page: Page | None, origin: str) -> str:
    html = _html(page)
    return (html_text.meta_content(html, "og:site_name") or (page.title or "").split("|")[0].split(" – ")[0].split(" - ")[0].strip()
            if page else "") or urlsplit(origin).netloc


# --- Access ----------------------------------------------------------------------------------

def ai_crawler_blocked(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    agents = [f.observed["agent"] for f in fs]
    blocked = {u for f in fs for u in f.observed.get("blocked_urls", [])}
    lines: list[str] = []
    kept_all: list[str] = []
    for agent in agents:
        keep: list[str] = []
        if ctx.robots is not None:
            rules, _ = ctx.robots.rules_for(agent)
            for r in rules:
                if not r.allow and not any(r.matches(_path(u)) for u in blocked):
                    keep.append(f"Disallow: {r.pattern}")
        lines += [f"User-agent: {agent}", "Allow: /", *keep, ""]
        kept_all += keep
    note = ("The Disallow lines kept above are the agent's current rules that block none of the crawled public "
            "pages." if kept_all else
            "Add Disallow lines for private paths (cart, checkout, account, search) if the site has them.")
    robots_url = fs[0].url
    return {
        "robots_url": robots_url,
        "agents": ", ".join(agents),
        "grep_pattern": "\\|".join([a.replace(".", "\\.") for a in agents] + ["\\*"]),
        "robots_lines": "\n".join(lines).rstrip(),
        "kept_note": note,
        "current_rules": _bullets([f"{f.observed['agent']}: {f.evidence}" + (
            f" (line {f.observed['rule_line']})" if f.observed.get("rule_line") else "") for f in fs]),
    }


def bot_challenge(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    agents = [f.observed["agent"] for f in fs]
    urls = [u for f in fs for u in affected_urls(f)]
    first = urls[0] if urls else ctx.origin + "/"
    curl = [f'curl -s -o /dev/null -w "%{{http_code}}\\n" -A "{_q(config.AGENT_USER_AGENTS.get(a, a))}" "{first}"'
            for a in agents]
    return {
        "agents": ", ".join(agents),
        "first_url": first,
        "curl_lines": "\n".join(curl),
        "ua_tokens": " or ".join(f'http.user_agent contains "{a}"' for a in agents),
        "pages": _bullets(list(dict.fromkeys(urls))),
        "responses": _bullets([f.evidence for f in fs]),
    }


def _missing_snippet(f: Finding) -> str:
    m = re.search(r'"([^"]{8,})"', f.evidence)
    return m.group(1)[:60] if m else ""


def js_only_content(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    checks = []
    for f in fs[:MAX_BLOCKS]:
        snippet = _missing_snippet(f)
        checks.append(f'curl -s "{f.url}" | grep -c "{_q(snippet)}"   # 0 means the text is not in the served HTML'
                      if snippet else f'curl -s "{f.url}" | wc -w')
    return {
        "curl_lines": "\n".join(checks),
        "pages": _bullets([f"{f.url} — {round(100 * f.observed.get('coverage', 0))}% of the rendered text is in "
                           f"the served HTML" for f in fs]),
    }


def noindex_key_page(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    curl, changes = [], []
    for f in fs[:MAX_BLOCKS]:
        curl.append(f'curl -sI "{f.url}" | grep -i "x-robots-tag"')
        curl.append(f'curl -s "{f.url}" | grep -io "<meta[^>]*robots[^>]*>"')
    for f in fs:
        for d in f.observed.get("directives", []):
            if d.get("source") == "meta":
                changes.append(f"{f.url}: remove or change the tag `{d.get('raw', '')}`")
            else:
                changes.append(f"{f.url}: remove `{d.get('directive')}` from the X-Robots-Tag header "
                               f"(for {d.get('agent', 'all')}), set in the server or CDN config")
    return {"curl_lines": "\n".join(curl), "changes": _bullets(changes, 15)}


def sitemap_gap(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    missing = [u for f in fs for u in f.observed.get("missing", [])]
    entries = "\n".join(f"  <url><loc>{u}</loc></url>" for u in missing[:20])
    if fs[0].observed.get("problem") == "missing":
        change = ("Serve /sitemap.xml listing every public page, for example:\n\n```xml\n"
                  '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                  f"  <url><loc>{ctx.origin}/</loc></url>\n</urlset>\n```\n\nand add `Sitemap: {ctx.origin}/sitemap.xml` "
                  "to robots.txt. Most frameworks and shop platforms can generate it.")
    else:
        change = ("Add these pages to the sitemap (or fix the URLs it lists so they match these):\n\n```xml\n"
                  f"{entries}\n```")
    return {"sitemap_url": f"{ctx.origin}/sitemap.xml", "change": change,
            "first_missing": missing[0] if missing else ctx.origin + "/"}


# --- Understand ------------------------------------------------------------------------------

def _organization(page: Page | None, ctx: FillContext) -> dict:
    social: list[str] = []
    for u in html_text.extract_links(_html(page), page.final_url if page else ctx.origin):
        host = urlsplit(u).netloc.lower()
        if any(host == h or host.endswith("." + h) for h in ("facebook.com", "instagram.com", "linkedin.com",
                                                                  "twitter.com", "x.com", "youtube.com", "tiktok.com",
                                                                  "pinterest.com")) and u not in social:
            social.append(u)
    return {
        "@context": "https://schema.org", "@type": "Organization",
        "name": _name_of(page, ctx.origin), "url": ctx.origin + "/",
        "logo": "REPLACE: absolute URL of the logo image",
        "sameAs": social[:6] or ["REPLACE: official social profile URLs"],
    }


def _price_from(page: Page | None) -> tuple[str | None, str | None]:
    if not page:
        return None, None
    for node in J.find(page.jsonld, wanted=J.PRODUCT_TYPES):
        for o in J.offer_prices(node.get("offers")) + J.offer_prices(node.get("hasVariant")):
            if o.get("price"):
                return str(o["price"]), o.get("currency")
    html = _html(page)
    price = html_text.meta_content(html, "product:price:amount") or html_text.meta_content(html, "og:price:amount")
    currency = html_text.meta_content(html, "product:price:currency") or html_text.meta_content(html, "og:price:currency")
    return price, currency


def _product(page: Page | None, ctx: FillContext) -> dict:
    price, currency = _price_from(page)
    html = _html(page)
    return {
        "@context": "https://schema.org", "@type": "Product",
        "name": _h1(page) or (page.title if page else None) or "REPLACE: product name",
        "description": html_text.meta_content(html, "description") or "REPLACE: one-sentence description",
        "image": html_text.meta_content(html, "og:image") or "REPLACE: absolute URL of the main image",
        "brand": {"@type": "Brand", "name": _name_of(ctx.pages_by_url.get(_norm(ctx.origin + "/")), ctx.origin)},
        "offers": {
            "@type": "Offer", "url": page.final_url if page else "REPLACE: page URL",
            "price": price or "REPLACE: price as a number, e.g. 499.00",
            "priceCurrency": currency or "REPLACE: ISO currency code, e.g. INR",
            "availability": "https://schema.org/InStock",
        },
    }


def _article(page: Page | None, ctx: FillContext) -> dict:
    html = _html(page)
    return {
        "@context": "https://schema.org", "@type": "Article",
        "headline": _h1(page) or (page.title if page else None) or "REPLACE: headline",
        "author": {"@type": "Person", "name": "REPLACE: author name (or an Organization)"},
        "datePublished": html_text.meta_content(html, "article:published_time") or "REPLACE: YYYY-MM-DD",
        "dateModified": html_text.meta_content(html, "article:modified_time") or "REPLACE: YYYY-MM-DD",
        "publisher": {"@type": "Organization", "name": _name_of(ctx.pages_by_url.get(_norm(ctx.origin + "/")), ctx.origin)},
    }


def _faq(page: Page | None, ctx: FillContext) -> dict:
    # The page's own question headings; the answers must be copied from the page.
    questions = [t.strip() for _, t in (html_text.headings(_html(page)) if page else []) if t.strip().endswith("?")]
    entities = [{"@type": "Question", "name": q,
                 "acceptedAnswer": {"@type": "Answer", "text": "REPLACE: the answer text exactly as shown on the page"}}
                for q in questions[:10]]
    if not entities:
        entities = [{"@type": "Question", "name": "REPLACE: question",
                     "acceptedAnswer": {"@type": "Answer", "text": "REPLACE: answer"}}]
    return {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": entities}


_BUILDERS = {"Organization": _organization, "Product": _product, "Article": _article, "FAQPage": _faq}


def structured_data_missing(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    blocks, curl = [], []
    for f in fs[:MAX_BLOCKS]:
        page = _page(ctx, f.url)
        label = f.observed.get("required_type")
        curl.append(f'curl -s "{f.url}" | grep -o \'"@type": *"[A-Za-z]*"\' | sort | uniq -c')
        if label in _BUILDERS:
            missing = f.observed.get("missing_properties")
            intro = (f"**{f.url}** has {label} JSON-LD but is missing {', '.join(missing)}; a complete block:"
                     if missing else f"**{f.url}**, add to the HTML the server sends (not with JavaScript):")
            blocks.append(intro + "\n\n```html\n" + _json_block(_BUILDERS[label](page, ctx)) + "\n```")
        else:
            blocks.append(f"**{f.url}**: fix the block(s) that do not parse: "
                          + "; ".join(f.observed.get("parse_errors", [])))
    more = len(fs) - MAX_BLOCKS
    if more > 0:
        blocks.append(f"The other {more} pages follow the same pattern, with each page's own values.")
    issues = [f"{f.url}: {f.evidence}" for f in fs]
    return {"curl_lines": "\n".join(curl), "blocks": "\n\n".join(blocks), "issues": _bullets(issues)}


def meta_heading_issue(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    curl = [f'curl -s "{f.url}" | grep -io "<title>.*</title>\\|<h[1-6][^>]*>\\|<meta name=\\"description\\"[^>]*>"'
            for f in fs[:MAX_BLOCKS]]
    return {"curl_lines": "\n".join(curl),
            "issues": _bullets([f"{f.url}: {i}" for f in fs for i in f.observed.get("issues", [f.evidence])], 20)}


def brand_unclear(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    f = fs[0]
    words = {"what": "what the brand offers", "who_for": "who it is for", "where": "where it operates"}
    stated = f.observed.get("stated", {}) or {}
    known = [f'{words.get(k, k)}: "{v.get("quote", "")}" ({_path(v.get("url", ""))})' for k, v in stated.items()
             if isinstance(v, dict) and v.get("quote")]
    draft = f.observed.get("draft_summary") or ctx.brand_draft
    draft_text = (f"> {DRAFT}\n>\n> {draft}" if draft else
                  "No draft: the AI stage did not produce one. Write two sentences stating "
                  + ", ".join(words.get(m, m) for m in f.observed.get("missing", [])) + ".")
    return {
        "missing": ", ".join(words.get(m, m) for m in f.observed.get("missing", [])),
        "known": _bullets(known) if known else "- nothing the model could quote",
        "draft": draft_text,
        "home": f.url,
    }


def _topic_word(question_id: str, question: str) -> str:
    from auditor.ai.tasks.buyer_questions import PAGE_WORDS

    stems = PAGE_WORDS.get(question_id) or ()
    return stems[0] if stems else next((w for w in re.findall(r"[A-Za-z]{5,}", question)), "")


def buyer_question_unanswered(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    items, faq, curl = [], [], []
    for f in fs:
        q, qid = f.observed.get("question", ""), f.observed.get("question_id", "")
        likely = f.observed.get("likely_on_uncrawled_pages") or []
        if likely:
            items.append(f"**{q}** ({f.finding_id}). Likely on: " + ", ".join(likely))
            word = _topic_word(qid, q)
            curl.append(f'curl -s "{likely[0]}" | grep -ic "{_q(word)}"' if word else f'curl -sI "{likely[0]}"')
            continue
        d = ctx.faq_drafts.get(qid)
        if d and d.get("answer"):
            warn = (f" Figures not found on the site: {', '.join(d['unsupported_numbers'])}; check them."
                    if d.get("unsupported_numbers") else "")
            fill = (" Fill in: " + "; ".join(d["missing_facts"]) + "." if d.get("missing_facts") else "")
            items.append(f"**{q}** ({f.finding_id})\n\n> {DRAFT}{warn}{fill}\n>\n> {d['answer']}")
            answer = d["answer"]
            word = _topic_word(qid, q)
            if word and len(curl) < MAX_BLOCKS:
                curl.append(f'curl -s "{f.url}" | grep -ic "{_q(word)}"   # how often the topic is mentioned')
        else:
            items.append(f"**{q}** ({f.finding_id})\n\n> No draft (the AI stage did not write one). Answer it in "
                         "one to three sentences on the page buyers would look at.")
            answer = "REPLACE: the answer as published on the page"
            word = _topic_word(qid, q)
            if word and len(curl) < MAX_BLOCKS:
                curl.append(f'curl -s "{f.url}" | grep -ic "{_q(word)}"   # how often the topic is mentioned')
        faq.append({"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": answer}})
    faq_block = ""
    if faq:
        faq_block = ("Once the answers are published as visible text, mark them up on the same page:\n\n```html\n"
                     + _json_block({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": faq})
                     + "\n```")
    if not curl:
        curl = [f'curl -s "{ctx.origin}/" | grep -ic "REPLACE: a word from the answer"']
    if faq:
        intro = ("Publish each answer as visible text on the page a buyer would look at (product, pricing, shipping "
                 "or FAQ page), in the HTML the server sends.")
    else:
        intro = ("Open each likely page. If it answers the question, make sure crawlers can find it: link it from the "
                 "home page or footer, list it in the sitemap, and keep the answer in the served HTML. If it does "
                 "not, publish the answer as text on the page a buyer would look at.")
    return {"items": "\n\n".join(items), "faq_block": faq_block, "curl_lines": "\n".join(curl[:MAX_BLOCKS]),
            "intro": intro}


# --- Cite ------------------------------------------------------------------------------------

def no_price_in_text(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    lines, curl = [], []
    for f in fs:
        where, value = f.observed.get("price_found_in"), f.observed.get("price_value")
        lines.append(f"{f.url}: " + (f"price {value} found only in {where}" if where else "no price anywhere"))
    for f in fs[:MAX_BLOCKS]:
        curl.append(f'curl -s "{f.url}" | grep -oE "(₹|Rs\\.?|INR|\\$|€|£) ?[0-9][0-9,.]*" | head')
    example = next((f.observed.get("price_value") for f in fs if f.observed.get("price_value")), None)
    return {"pages": _bullets(lines), "curl_lines": "\n".join(curl),
            "example_price": str(example) if example else "REPLACE: price with currency, e.g. ₹499"}


def canonical_issue(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    curl = [f'curl -s "{f.url}" | grep -io "<link[^>]*canonical[^>]*>"; curl -sI "{f.url}" | grep -i "^link"'
            for f in fs[:MAX_BLOCKS]]
    tags = [f'{f.url}: <link rel="canonical" href="{f.url}">   ({f.evidence})' for f in fs]
    return {"curl_lines": "\n".join(curl), "tags": _bullets(tags)}


def author_date_missing(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    curl = [f'curl -s "{f.url}" | grep -ioE "<time[^>]*>|rel=\\"author\\"|\\"datePublished\\"|\\"author\\""'
            for f in fs[:MAX_BLOCKS]]
    return {"curl_lines": "\n".join(curl),
            "pages": _bullets([f"{f.url}: missing {', '.join(f.observed.get('missing', []))}" for f in fs])}


def entity_details_missing(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    f = fs[0]
    missing = f.observed.get("missing", [])
    social = f.observed.get("social_links_on_home") or []
    fragment: dict = {"@context": "https://schema.org", "@type": "Organization",
                      "name": _name_of(_page(ctx, f.url), ctx.origin), "url": ctx.origin + "/"}
    if "address" in missing:
        fragment["address"] = {"@type": "PostalAddress", "streetAddress": "REPLACE", "addressLocality": "REPLACE",
                               "postalCode": "REPLACE", "addressCountry": "REPLACE: ISO country code"}
    if "sameAs" in missing:
        fragment["sameAs"] = social[:6] or ["REPLACE: official social profile URLs"]
    return {"missing": ", ".join(missing) or "none", "home": f.url, "block": _json_block(fragment),
            "social_note": (f"The home page already links to these profiles: {', '.join(social[:6])}." if social else "")}


def fact_inconsistent(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    items, curl = [], []
    for f in fs:
        vals = f.observed.get("values", [])
        items.append(f"{f.finding_id}: {f.observed.get('entity')} {f.observed.get('attribute', '').replace('_', ' ')}\n"
                     + "\n".join(f'  - {v.get("value")} {v.get("unit") or ""} on {v.get("url")}: "{v.get("quote")}"'
                                 for v in vals))
        for v in vals[:2]:
            if len(curl) < 2 * MAX_BLOCKS:
                curl.append(f'curl -s "{v.get("url")}" | grep -o "{_q(str(v.get("value")))}" | head -3')
    return {"items": "\n".join(items), "curl_lines": "\n".join(curl)}


_EVIDENCE_BY_KIND = {
    "statistic": "where the figure comes from: the survey or data source, its date and sample size, with a link",
    "scientific": "the study or test behind it: who ran it, when, on how many people, with a link to the paper "
                  "or report",
    "superlative": "what makes it true: the ranking, award or comparison, who made it and when, with a link",
    "comparative": "what it was compared with, how it was measured and the result, with a source",
    "environmental": "the measurement or certificate behind it (e.g. a life-cycle assessment, recycled-content "
                     "figure or certifying body), with a link",
    "certification": "the certifying body, the certificate number and a link to verify it",
}


def claim_unsupported(rec: Recommendation, fs: list[Finding], ctx: FillContext) -> dict:
    items, curl = [], []
    for f in fs:
        kind = f.observed.get("kind", "")
        need = _EVIDENCE_BY_KIND.get(kind, "the source behind the claim (a study, figure, award or certificate), with a link")
        quote = f.observed.get("quote", "")
        items.append(f'**"{quote}"** on {f.url} ({f.finding_id}, {kind or "claim"})\n'
                     f"  - Add next to it: {need}.\n"
                     f'  - For example: `<p>{_short(quote)} <a href="REPLACE: source URL">Source: REPLACE: name of the study or body, year</a></p>`\n'
                     "  - If no source exists, soften or remove the claim.")
        if len(curl) < MAX_BLOCKS and quote:
            curl.append(f'curl -s "{f.url}" | grep -ic "{_q(quote[:40])}"')
    return {"items": "\n\n".join(items), "curl_lines": "\n".join(curl)}


FILLERS = {
    "ai_crawler_blocked": ai_crawler_blocked, "bot_challenge": bot_challenge, "js_only_content": js_only_content,
    "noindex_key_page": noindex_key_page, "sitemap_gap": sitemap_gap,
    "structured_data_missing": structured_data_missing, "meta_heading_issue": meta_heading_issue,
    "no_price_in_text": no_price_in_text, "canonical_issue": canonical_issue,
    "author_date_missing": author_date_missing, "entity_details_missing": entity_details_missing,
    "brand_unclear": brand_unclear, "buyer_question_unanswered": buyer_question_unanswered,
    "fact_inconsistent": fact_inconsistent, "claim_unsupported": claim_unsupported,
}
