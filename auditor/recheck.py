"""--recheck <finding-id | rec-id>: run the check behind saved findings again on the live site.

    python audit.py https://example.com --recheck access-003
    python audit.py https://example.com --recheck rec-02 --run runs/example.com/2026-12-10T104200
    python audit.py https://example.com --recheck understand-014 --page https://example.com/faq

What is fetched again (read-only, same client, same 1 request/second limit):
- robots.txt, always, so the crawler still obeys the site's current rules;
- the sitemap, when the check is `sitemap`;
- the pages the findings are about (for AI findings also the pages they read, and the
  likely pages an unverified buyer question names), plus any --page URLs where the fix
  was made. Every other page comes from the saved run.

Technical checks then run again on those pages. AI tasks run again through the LLM cache:
a page that did not change gives the same input, so the cached verdict is reused and costs
no quota; a changed page is a new input and gets a new verdict.

Each finding comes back as fixed, still present (with the new evidence) or not checked
(with the reason). The results are printed and appended to rechecks.jsonl in the run folder;
the saved findings are not changed.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from auditor import config, html_text, store
from auditor.ai.llm import LLM
from auditor.ai.stage import run_ai_stage
from auditor.browser import LockedBrowser
from auditor.checks.base import CheckContext
from auditor.checks.registry import ALIASES, SITE_CHECKS, run_checks
from auditor.crawler import fetch_page, fetch_robots, fetch_sitemap_urls, home_of, now_iso, origin_of
from auditor.finding_types import AI_TASKS
from auditor.models import Finding, Page
from auditor.recommend import affected_urls
from auditor.safe_client import SafeClient

# Checks that judge robots.txt or the sitemap, not the content of particular pages.
FILE_CHECKS = {"robots_ai_agents", "sitemap"}


@dataclass
class RecheckResult:
    finding_id: str
    check: str
    url: str
    status: str  # fixed | still present | not checked
    detail: str = ""
    new_evidence: list[str] = field(default_factory=list)


def _norm(url: str) -> str:
    return html_text.normalise_url(url).rstrip("/")


def resolve(run_dir: Path, target: str) -> list[Finding]:
    """The saved findings a finding ID or recommendation ID stands for."""
    findings = store.load_findings(run_dir)
    if target.startswith("rec-"):
        recs = store.load_recommendations(run_dir)
        if not recs:  # an older run: rank its findings now, the same way the report does
            from auditor.recommend import build

            pages = store.load_pages(run_dir) if (run_dir / "pages.json").exists() else []
            recs = build(findings, pages)
        rec = next((r for r in recs if r.id == target), None)
        if rec is None:
            raise LookupError(f"{target} is not in {run_dir / 'recommendations.json'}; known: "
                              + ", ".join(r.id for r in recs))
        by_id = {f.finding_id: f for f in findings}
        return [by_id[i] for i in rec.finding_ids]
    match = [f for f in findings if f.finding_id == target]
    if not match:
        raise LookupError(f"{target} is not in {run_dir / 'findings.json'}")
    return match


def pages_to_fetch(f: Finding, home: str) -> list[str]:
    """The pages whose current version decides whether this finding still holds."""
    if f.check in FILE_CHECKS:
        return []
    if f.check == "fetch_as_agent":
        return affected_urls(f)
    if f.check == "brand_clarity":
        return [home, *f.observed.get("pages_read", [])]
    if f.check == "buyer_questions":
        return [home, *f.observed.get("pages_read", []), *(f.observed.get("likely_on_uncrawled_pages") or [])]
    if f.check == "fact_consistency":
        return affected_urls(f)
    return [f.url]


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", (text or "").lower()))


def same_issue(old: Finding, new: Finding) -> bool:
    """Whether a finding from the re-run is the saved finding again."""
    if old.check != new.check:
        return False
    o, n = old.observed, new.observed
    if old.check in ("robots_ai_agents", "fetch_as_agent"):
        return o.get("agent") == n.get("agent")
    if old.check in ("sitemap", "entity_details", "brand_clarity"):
        return True
    if old.check == "buyer_questions":
        return o.get("question_id") == n.get("question_id")
    if old.check == "claim_support":
        a, b = _words(o.get("quote", "")), _words(n.get("quote", ""))
        return bool(a and b) and len(a & b) / min(len(a), len(b)) >= 0.6
    if old.check == "fact_consistency":
        return (str(o.get("entity", "")).lower(), o.get("attribute")) == (str(n.get("entity", "")).lower(), n.get("attribute"))
    if old.check == "jsonld":
        return _norm(old.url) == _norm(new.url) and o.get("required_type") == n.get("required_type")
    return _norm(old.url) == _norm(new.url)


def _brand_context(run_dir: Path) -> tuple[str, str] | None:
    for t in (store.load_ai_outputs(run_dir) or {}).get("tasks", []):
        if t["task"] == "brand_clarity" and t.get("replies"):
            r = t["replies"][0]
            return r.get("business_kind", "other"), r.get("brand_name", "")
    return None


def run(run_dir: Path, target: str, client: SafeClient, browser: LockedBrowser, llm: LLM | None = None,
        extra_urls: list[str] | None = None, emit: Callable[[str], None] = print) -> list[RecheckResult]:
    old = resolve(run_dir, target)
    log = store.load_run_log(run_dir)
    origin = origin_of(log.start_url)
    home = home_of(log.start_url)
    pages = store.load_pages(run_dir)
    sitemap_urls_file = run_dir / "sitemap_urls.json"
    sitemap_urls = json.loads(sitemap_urls_file.read_text(encoding="utf-8")) if sitemap_urls_file.exists() else []
    sitemap = log.sitemap

    emit(f"reading {origin}/robots.txt")
    robots = fetch_robots(client, origin)
    if robots.mode == "disallow_all":
        return [RecheckResult(f.finding_id, f.check, f.url, "not checked",
                              f"robots.txt answered {robots.status or 'nothing'}: the site is treated as disallowed")
                for f in old]
    if any(f.check == "sitemap" for f in old):
        emit("reading sitemap")
        sitemap_urls, sitemap = fetch_sitemap_urls(client, origin, robots, log.section, bool(log.section))

    # Fetch the pages that decide each finding, plus the pages the developer names.
    wanted = list(dict.fromkeys(u for f in old for u in pages_to_fetch(f, home)))
    wanted += [u for u in (extra_urls or []) if u not in wanted]
    unreachable: dict[str, str] = {}
    by_url = {_norm(p.url): p for p in pages} | {_norm(p.final_url): p for p in pages}
    next_index = max((p.index for p in pages), default=-1) + 1
    for url in wanted:
        if not html_text.same_site(url, origin):
            unreachable[_norm(url)] = "not on the audited site"
            continue
        if not robots.can_fetch(config.CRAWLER_TOKEN, url):
            unreachable[_norm(url)] = "robots.txt disallows our crawler"
            continue
        saved = by_url.get(_norm(url))
        emit(f"fetching {url}")
        fresh = fetch_page(url, saved.index if saved else next_index, client, browser)
        if fresh.status is None or fresh.status >= 400:
            unreachable[_norm(url)] = f"could not fetch it now ({fresh.status or '; '.join(fresh.notes)})"
            continue
        if fresh.shows_error:
            unreachable[_norm(url)] = fresh.shows_error
            continue
        if saved is None:
            next_index += 1
            pages.append(fresh)
        else:
            pages[pages.index(saved)] = fresh
        by_url[_norm(url)] = by_url[_norm(fresh.final_url)] = fresh

    ctx = CheckContext(origin=origin, pages=pages, robots=robots, sitemap=sitemap, sitemap_urls=sitemap_urls,
                       run_log=log.model_copy(deep=True), client=client)
    new_by_check: dict[str, list[Finding]] = {}
    problems: dict[str, str] = {}
    for check in dict.fromkeys(f.check for f in old):
        if check in AI_TASKS:
            if llm is None:
                problems[check] = "AI checks need the LLM (run without --no-ai)"
                continue
            ai_log = log.model_copy(deep=True)
            ai_log.partial_stages = []
            emit(f"running {check} again")
            ai = run_ai_stage(pages, ai_log, llm, None, [check], _brand_context(run_dir), known_urls=sitemap_urls)
            stage_errors = [s for s in ai_log.partial_stages if s.startswith(f"ai:{check}") or s.startswith("ai: ")]
            if stage_errors:
                problems[check] = stage_errors[0]
            new_by_check[check] = [f for f in ai.findings if f.check == check]
            continue
        name = ALIASES.get(check, check)
        emit(f"running {check} again")
        if check in FILE_CHECKS or check in SITE_CHECKS:
            found = run_checks(ctx, names=[name])
        else:
            found = []
            for url in dict.fromkeys(u for f in old if f.check == check for u in pages_to_fetch(f, home)):
                if _norm(url) in unreachable:
                    continue
                try:
                    found += run_checks(ctx, names=[name], url=url)
                except LookupError:
                    continue
        new_by_check[check] = found

    results = []
    for f in old:
        decisive = [u for u in pages_to_fetch(f, home) if f.check not in AI_TASKS or _norm(u) == _norm(f.url)]
        blocked = [f"{u}: {unreachable[_norm(u)]}" for u in decisive if _norm(u) in unreachable]
        if f.check in problems:
            results.append(RecheckResult(f.finding_id, f.check, f.url, "not checked", problems[f.check]))
        elif blocked and len(blocked) == len(decisive):
            results.append(RecheckResult(f.finding_id, f.check, f.url, "not checked", "; ".join(blocked)))
        else:
            again = [n for n in new_by_check.get(f.check, []) if same_issue(f, n)]
            status = "still present" if again else "fixed"
            note = "; ".join(blocked)
            if not again and f.check == "buyer_questions" and not f.observed.get("verified", True):
                # An unverified finding clears when the page the crawl had missed answers it.
                note = "answered once the likely page(s) were read: " + ", ".join(
                    f.observed.get("likely_on_uncrawled_pages") or [])
            results.append(RecheckResult(f.finding_id, f.check, f.url, status, note, [n.evidence for n in again]))

    with (run_dir / "rechecks.jsonl").open("a", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps({"checked_at": now_iso(), "target": target, **asdict(r)}, ensure_ascii=False) + "\n")
    return results
