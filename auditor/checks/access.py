"""Access checks: can AI crawlers reach the pages? (spec: 5 checks, plus llms.txt as information)

robots_ai_agents  robots.txt blocks an AI agent from pages we crawled
fetch_as_agent    a key page refuses or challenges an AI user agent that robots allows
js_dependency     raw HTML holds under 30% of the text a browser renders
robots_meta       noindex / nosnippet in a meta tag or X-Robots-Tag on a crawled page
sitemap           no sitemap, or crawled pages missing from it
"""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from auditor import config, html_text
from auditor.checks.base import CheckContext, canonical_elsewhere, new_finding, sha256_text
from auditor.crawler import now_iso
from auditor.models import Finding, Page

# --- robots_ai_agents ------------------------------------------------------------


def _agent_severity(agent: str) -> int:
    return 3 if config.AGENT_PURPOSE[agent] in ("search", "user_request") else 2


def robots_ai_agents(ctx: CheckContext) -> list[Finding]:
    robots = ctx.robots
    urls = [p.final_url for p in ctx.live_pages()] or [ctx.origin + "/"]
    findings: list[Finding] = []
    for agent in config.AI_AGENTS:
        blocked: list[str] = []
        rules: list[str] = []
        first_rule = None
        group = None
        for url in urls:
            allowed, rule, matched = robots.decide(agent, url)
            if allowed:
                continue
            blocked.append(url)
            if rule is not None and str(rule) not in rules:
                rules.append(str(rule))
            first_rule = first_rule or rule
            group = group or matched
        if not blocked:
            continue
        if robots.mode == "disallow_all":
            evidence = (f"robots.txt answered {robots.status or 'nothing'}: crawlers must then treat "
                        "the whole site as disallowed")
        else:
            label = agent if group and group != "*" else "*"
            evidence = f"User-agent: {label} / {first_rule}"
        findings.append(new_finding(
            "robots_ai_agents",
            robots.url,
            evidence,
            {
                "agent": agent,
                "purpose": config.AGENT_PURPOSE[agent],
                "matched_group": group,
                "rules": rules,
                "rule_line": first_rule.line if first_rule else None,
                "robots_status": robots.status,
                "blocked_count": len(blocked),
                "pages_checked": len(urls),
                "blocked_urls": blocked[:10],
            },
            fetched_at=robots.fetched_at,
            page_hash=sha256_text(robots.text),
            severity=_agent_severity(agent),
        ))
    return findings


# --- fetch_as_agent ---------------------------------------------------------------

BLOCK_STATUSES = {401, 403, 429, 503}
CHALLENGE_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "cf-chl",
    "challenge-platform",
    "verify you are human",
    "are you a robot",
    "captcha",
    "access denied",
    "request unsuccessful. incapsula",
    "_incapsula_resource",
    "px-captcha",
    "datadome",
    "pardon our interruption",
)
_HEAD_CHARS = 6000  # markers are looked for near the top of the page, where challenge pages put them


def _challenge_marker(html: str) -> str | None:
    head = (html or "")[:_HEAD_CHARS].lower()
    return next((m for m in CHALLENGE_MARKERS if m in head), None)


def block_reason(status: int, headers: dict[str, str], html: str, baseline: Page) -> str | None:
    """Why an agent's response counts as blocked, compared with our crawler's response to the same page."""
    if status in BLOCK_STATUSES:
        return f"HTTP {status}"
    if "cf-mitigated" in headers:
        return f"challenge (cf-mitigated: {headers['cf-mitigated']})"
    marker = _challenge_marker(html)
    if marker and marker not in (baseline.raw_html or "")[:_HEAD_CHARS].lower():
        return f'challenge page ("{marker}")'
    agent_len = len(html_text.visible_text(html)) if html else 0
    base_len = len(baseline.raw_text)
    if status == 200 and base_len >= 200 and agent_len < 0.2 * base_len:
        return f"served {agent_len} characters of text instead of {base_len}"
    return None


def fetch_as_agent(ctx: CheckContext) -> list[Finding]:
    if ctx.client is None:
        return []
    keys = ctx.key_pages()
    log = ctx.run_log
    findings: list[Finding] = []
    for agent in config.AI_AGENTS:
        if agent in config.ROBOTS_ONLY_TOKENS:
            log.skipped_agent_fetches.append({"agent": agent, "url": "*",
                                              "reason": "robots.txt token only; no crawler sends it"})
            continue
        results: list[dict] = []
        for page in keys:
            url = page.final_url
            if not ctx.robots.can_fetch(agent, url):
                log.skipped_agent_fetches.append({"agent": agent, "url": url,
                                                  "reason": "disallowed by robots.txt for this agent"})
                continue
            try:
                res = ctx.client.get(url, user_agent=config.AGENT_USER_AGENTS[agent])
            except Exception as exc:  # noqa: BLE001 - a failed fetch is recorded, not counted as a block
                results.append({"url": url, "status": None, "reason": None,
                                "error": f"{type(exc).__name__}"})
                continue
            reason = block_reason(res.status, res.headers, res.text, page)
            results.append({
                "url": url,
                "status": res.status,
                "baseline_status": page.status,
                "reason": reason,
                "retried_after_429": res.retried_after_429,
                "title": html_text.title_of(res.text) if res.text else None,
                "fetched_at": now_iso(),
            })
        blocked = [r for r in results if r["reason"]]
        if not blocked:
            continue
        first = blocked[0]
        title = f' titled "{first["title"]}"' if first.get("title") else ""
        findings.append(new_finding(
            "fetch_as_agent",
            first["url"],
            f"As {agent}: {first['reason']}{title}; our crawler got HTTP {first['baseline_status']} with page text",
            {
                "agent": agent,
                "purpose": config.AGENT_PURPOSE[agent],
                "user_agent": config.AGENT_USER_AGENTS[agent],
                "pages": results,
                "blocked_count": len(blocked),
                "limitation": "tests user-agent rules only; real AI crawlers may also be checked by IP",
            },
            fetched_at=first["fetched_at"],
            severity=_agent_severity(agent),
        ))
    return findings


# --- js_dependency --------------------------------------------------------------------

_WORD = re.compile(r"\w+", re.UNICODE)


def words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def text_coverage(raw_text: str, rendered_text: str) -> float:
    """Share of the rendered words that also appear in the raw HTML text (counting repeats)."""
    rendered = Counter(words(rendered_text))
    total = sum(rendered.values())
    if total == 0:
        return 1.0
    raw = Counter(words(raw_text))
    return sum(min(n, raw[w]) for w, n in rendered.items()) / total


def _missing_snippet(raw_text: str, rendered_text: str) -> str:
    raw_words = set(words(raw_text))
    for line in rendered_text.splitlines():
        ws = words(line)
        if len(ws) >= 5 and sum(w not in raw_words for w in ws) / len(ws) > 0.5:
            return line.strip()[:200]
    return rendered_text.strip()[:200]


def js_dependency(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ctx.live_pages():
        if page.rendered_text is None:
            continue
        rendered_words = len(words(page.rendered_text))
        if rendered_words < config.JS_MIN_RENDERED_WORDS:
            continue
        coverage = text_coverage(page.raw_text, page.rendered_text)
        if coverage >= config.JS_TEXT_COVERAGE_MIN:
            continue
        snippet = _missing_snippet(page.raw_text, page.rendered_text)
        findings.append(new_finding(
            "js_dependency",
            page.final_url,
            f'Only {coverage:.0%} of the rendered text is in the raw HTML. Missing without JavaScript: "{snippet}"',
            {"coverage": round(coverage, 3), "raw_words": len(words(page.raw_text)),
             "rendered_words": rendered_words, "page_type": page.page_type},
            fetched_at=page.fetched_at,
            page_hash=page.page_hash,
        ))
    return findings


# --- robots_meta ------------------------------------------------------------------------

# Meta names / X-Robots-Tag prefixes that affect AI answers: generic, Google (AI Overviews
# follow Googlebot directives), Bing (used by several AI search products), and the AI agents.
_RELEVANT_AGENTS = {"robots", "googlebot", "bingbot"} | {a.lower() for a in config.AI_AGENTS}
_COLON_DIRECTIVES = {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}


def _blocking(directive: str) -> str | None:
    d = re.sub(r"\s+", "", directive.lower())
    if d in ("noindex", "none", "nosnippet"):
        return d
    if d == "max-snippet:0":
        return "max-snippet:0"
    return None


def parse_x_robots_tag(value: str) -> list[tuple[str | None, str]]:
    """[(agent or None, directive)] from an X-Robots-Tag header value."""
    out: list[tuple[str | None, str]] = []
    agent: str | None = None
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.+)$", part)
        if m and m.group(1).lower() not in _COLON_DIRECTIVES:
            agent, part = m.group(1).lower(), m.group(2).strip()
        out.append((agent, part))
    return out


def _meta_hits(html: str) -> list[dict]:
    hits = []
    for tag in BeautifulSoup(html or "", "lxml").find_all("meta"):
        name = (tag.get("name") or "").strip().lower()
        if name not in _RELEVANT_AGENTS:
            continue
        for directive in (tag.get("content") or "").split(","):
            block = _blocking(directive)
            if block:
                hits.append({"source": "meta", "agent": name, "directive": block, "raw": str(tag)[:200]})
    return hits


def robots_meta(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    for page in ctx.live_pages():
        hits: list[dict] = []
        header = page.headers.get("x-robots-tag")
        if header:
            for agent, directive in parse_x_robots_tag(header):
                block = _blocking(directive)
                if block and (agent is None or agent in _RELEVANT_AGENTS):
                    hits.append({"source": "header", "agent": agent or "all", "directive": block,
                                 "raw": f"X-Robots-Tag: {header}"[:200]})
        raw_hits = _meta_hits(page.raw_html)
        rendered_hits = _meta_hits(page.rendered_html or "")
        raw_keys = {(h["agent"], h["directive"]) for h in raw_hits}
        for h in raw_hits:
            h["in"] = "raw"
        for h in rendered_hits:
            if (h["agent"], h["directive"]) not in raw_keys:
                h["in"] = "rendered only (added by JavaScript)"
                raw_hits.append(h)
        hits.extend(raw_hits)
        if not hits:
            continue
        findings.append(new_finding(
            "robots_meta",
            page.final_url,
            "; ".join(dict.fromkeys(h["raw"] for h in hits)),
            {"directives": hits, "page_type": page.page_type},
            fetched_at=page.fetched_at,
            page_hash=page.page_hash,
        ))
    return findings


# --- sitemap ---------------------------------------------------------------------------------


def _compare_key(url: str) -> str:
    parts = urlsplit(html_text.normalise_url(url))
    key = html_text.site_key(url) + (parts.path.rstrip("/") or "/")
    return key + ("?" + parts.query if parts.query else "")


def sitemap(ctx: CheckContext) -> list[Finding]:
    info = ctx.sitemap
    if info.get("not_read"):
        return []  # the crawl stopped before the sitemap: nothing is known about it
    sources = info.get("sources", [])
    where = sources[0]["url"] if sources else (ctx.robots.sitemaps or [ctx.origin + "/sitemap.xml"])[0]
    if not info.get("found"):
        tried = "; ".join(f"GET {s['url']} -> {s['status']}" for s in sources) or "; ".join(info.get("errors", []))
        return [new_finding(
            "sitemap",
            where,
            f"No readable sitemap. {tried or 'Nothing to fetch.'}",
            {"problem": "missing", "sources": sources, "errors": info.get("errors", []),
             "robots_sitemap_lines": ctx.robots.sitemaps},
            fetched_at=info.get("fetched_at"),
        )]
    if not info.get("complete", True):
        ctx.run_log.notes.append("sitemap: too large to read fully, so key pages were not checked against it")
        return []
    listed = {_compare_key(u) for u in ctx.sitemap_urls}
    ok = [p for p in ctx.live_pages() if p.status == 200]
    # A page that names another URL as canonical asks for that URL to be indexed; the
    # sitemap should list the canonical URL, not this one.
    key_pages = [p for p in ok if not canonical_elsewhere(p)]
    missing = [p.final_url for p in key_pages
               if _compare_key(p.final_url) not in listed and _compare_key(p.url) not in listed]
    if not missing:
        return []
    return [new_finding(
        "sitemap",
        where,
        f"{len(missing)} of {len(key_pages)} crawled pages are not in the sitemap, e.g. {missing[0]}",
        {"problem": "key_pages_missing", "missing": missing, "pages_checked": len(key_pages),
         "skipped_canonical_elsewhere": len(ok) - len(key_pages),
         "sitemap_url_count": info.get("url_count")},
        fetched_at=info.get("fetched_at"),
    )]


# --- llms.txt (information only) -----------------------------------------------------


def llms_txt_info(ctx: CheckContext) -> None:
    """Record whether /llms.txt exists. A proposal, not a standard: never a finding."""
    url = ctx.origin + "/llms.txt"
    info: dict = {"url": url, "note": "llms.txt is a proposal, not an adopted standard; reported for information only"}
    if ctx.client is None:
        return
    if not ctx.robots.can_fetch(config.CRAWLER_TOKEN, url):
        info["status"] = None
        info["present"] = None
        info["skipped"] = "disallowed by robots.txt for our crawler"
    else:
        try:
            res = ctx.client.get(url)
            text = res.text if res.status == 200 and not res.is_html else ""
            info.update(status=res.status, present=bool(text.strip()), bytes=len(res.content),
                        first_line=text.strip().splitlines()[0][:200] if text.strip() else None)
        except Exception as exc:  # noqa: BLE001
            info.update(status=None, present=None, error=type(exc).__name__)
    ctx.run_log.llms_txt = info
