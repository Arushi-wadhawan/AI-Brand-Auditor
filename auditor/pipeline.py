"""The audit stages in order. audit.py and the tests both run this.

crawl -> 13 technical checks -> passages and the four AI tasks.
Later days add recommendations and the handoff.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from auditor import store
from auditor.ai.llm import LLM
from auditor.ai.stage import AIStageResult, run_ai_stage
from auditor.browser import LockedBrowser
from auditor.checks.base import CheckContext, assign_ids
from auditor.checks.registry import run_checks
from auditor.crawler import CrawlResult, crawl, normalise_start, now_iso
from auditor.models import Finding, RunLog
from auditor.safe_client import SafeClient

EventSink = Callable[[dict], None]


@dataclass
class AuditResult:
    crawl: CrawlResult
    findings: list[Finding]
    log: RunLog
    started: datetime
    ai: AIStageResult | None = None
    llm: LLM | None = None


def run_audit(
    url: str,
    max_pages: int,
    mode: str,
    client: SafeClient,
    browser: LockedBrowser,
    on_event: EventSink | None = None,
    llm: LLM | None = None,
    ai_tasks: list[str] | None = None,
) -> AuditResult:
    """llm=None runs the technical stages only (the tests, and audit.py --no-ai)."""
    emit = on_event or (lambda e: None)
    start_url = normalise_start(url)
    started = datetime.now()
    log = RunLog(site=start_url, start_url=start_url, mode=mode, max_pages=max_pages, started_at=now_iso())

    result = crawl(start_url, max_pages, client, browser, on_event=emit)
    log.robots = result.robots.summary()
    log.sitemap = result.sitemap
    log.crawl_skipped = result.skipped
    log.crawl_blocked = result.blocked
    log.home_redirect = result.home_redirect
    log.section = result.section
    log.notes += result.notes
    if result.blocked:
        log.partial_stages.append(f"crawl: {result.blocked}; no pages were audited")

    ctx = CheckContext(
        origin=result.origin,
        pages=result.pages,
        robots=result.robots,
        sitemap=result.sitemap,
        sitemap_urls=result.sitemap_urls,
        run_log=log,
        client=client,
    )
    findings = run_checks(ctx, on_event=emit)

    ai = None
    if llm is not None and not result.blocked:
        ai = run_ai_stage(result.pages, log, llm, emit, ai_tasks, known_urls=result.sitemap_urls)
        findings = assign_ids(findings + ai.findings)

    # Counted last, so the AI-agent fetches and llms.txt are included.
    log.site_requests = client.request_counts
    log.browser_requests = browser.request_counts
    log.browser_blocked = list(browser.blocked)
    log.browser_skipped_resources = browser.skipped_resources
    log.browser_asset_cache_hits = browser.asset_cache_hits
    log.finished_at = now_iso()
    return AuditResult(result, findings, log, started, ai, llm)


def save(audit: AuditResult, runs_root: Path) -> Path:
    run_dir = store.new_run_dir(runs_root, audit.crawl.origin, audit.started)
    store.save_crawl(run_dir, audit.crawl)
    store.save_findings(run_dir, audit.findings)
    if audit.ai is not None:
        store.save_passages(run_dir, audit.ai.passages)
        store.save_ai_outputs(run_dir, audit.ai.as_json(audit.llm))
    store.save_run_log(run_dir, audit.log)
    return run_dir
