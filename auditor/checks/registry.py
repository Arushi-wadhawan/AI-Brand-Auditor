"""Check name -> function. run_checks runs them in order and numbers the findings.

Any check can run alone, on the whole crawl or on one URL:

    run_checks(ctx, names=["canonical"], url="https://example.com/about")

Page checks then see only that page. Site checks (entity_details) need every page to
decide, so they run on the whole crawl and keep the findings for that URL.
"""

from __future__ import annotations

import dataclasses
from typing import Callable

from auditor import html_text
from auditor.checks import access, cite, facts, understand
from auditor.checks.base import CheckContext, assign_ids
from auditor.finding_types import TECHNICAL_CHECKS
from auditor.models import Finding

CheckFn = Callable[[CheckContext], list[Finding]]

ACCESS_CHECKS: dict[str, CheckFn] = {
    "robots_ai_agents": access.robots_ai_agents,
    "fetch_as_agent": access.fetch_as_agent,
    "js_dependency": access.js_dependency,
    "robots_meta": access.robots_meta,
    "sitemap": access.sitemap,
}
UNDERSTAND_CHECKS: dict[str, CheckFn] = {
    "page_type": understand.page_type,
    "jsonld": understand.jsonld,
    "meta_headings": understand.meta_headings,
    "facts_in_text": facts.facts_in_text,
}
CITE_CHECKS: dict[str, CheckFn] = {
    "canonical": cite.canonical,
    "facts_numeric": facts.facts_numeric,
    "author_date": cite.author_date,
    "entity_details": cite.entity_details,
}
CHECKS: dict[str, CheckFn] = {**ACCESS_CHECKS, **UNDERSTAND_CHECKS, **CITE_CHECKS}
assert tuple(sorted(CHECKS)) == tuple(sorted(TECHNICAL_CHECKS)), "registry and finding_types disagree"

# Checks that judge the site as a whole, so they need every page even for one URL.
SITE_CHECKS = frozenset({"entity_details"})

# Names that share one implementation: a full run calls it once (plan 5.4).
ALIASES = {"facts_numeric": "facts_in_text"}

# Steps that record information in the run log but never raise findings.
INFO_STEPS: dict[str, Callable[[CheckContext], None]] = {
    "llms_txt": access.llms_txt_info,
}


def _same_page(a: str, b: str) -> bool:
    return html_text.normalise_url(a).rstrip("/") == html_text.normalise_url(b).rstrip("/")


def _scoped(ctx: CheckContext, url: str) -> CheckContext:
    pages = [p for p in ctx.pages if _same_page(p.final_url, url) or _same_page(p.url, url)]
    if not pages:
        raise LookupError(f"{url} is not among the crawled pages")
    return dataclasses.replace(ctx, pages=pages)


def run_checks(
    ctx: CheckContext,
    names: list[str] | None = None,
    on_event=None,
    url: str | None = None,
) -> list[Finding]:
    emit = on_event or (lambda e: None)
    unknown = [n for n in names or [] if n not in CHECKS]
    if unknown:
        raise KeyError(f"unknown check(s): {', '.join(unknown)}; known: {', '.join(CHECKS)}")
    wanted = list(dict.fromkeys(ALIASES.get(n, n) for n in names)) if names else None

    findings: list[Finding] = []
    for name, fn in CHECKS.items():
        if name in ALIASES or (wanted and name not in wanted):
            continue
        scope = ctx if url is None or name in SITE_CHECKS else _scoped(ctx, url)
        try:
            found = fn(scope)
        except Exception as exc:  # noqa: BLE001 - one broken check must not lose the others' findings
            ctx.run_log.notes.append(f"check {name} failed: {type(exc).__name__}: {str(exc)[:200]}")
            ctx.run_log.partial_stages.append(f"technical_checks:{name}")
            found = []
        if url is not None and name in SITE_CHECKS:
            found = [f for f in found if _same_page(f.url, url)]
        findings.extend(found)
        label = name + (" (+facts_numeric)" if name == "facts_in_text" else "")
        emit({"stage": "technical_checks", "findings_raised": len(findings),
              "message": f"{label}: {len(found)} finding(s)"})
    if not names and url is None:
        for name, step in INFO_STEPS.items():
            try:
                step(ctx)
            except Exception as exc:  # noqa: BLE001
                ctx.run_log.notes.append(f"{name} failed: {type(exc).__name__}")
    return assign_ids(findings)
