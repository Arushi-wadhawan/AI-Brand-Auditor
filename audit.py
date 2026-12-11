"""Command line entry point.

    python audit.py https://example.com            # full mode, up to 25 pages
    python audit.py https://example.com --demo     # demo mode, up to 10 pages
    python audit.py https://example.com --no-ai    # technical checks only, no LLM calls

    # Run the AI stage again on the latest saved run (no site requests; LLM calls or cache):
    python audit.py https://example.com --ai-only

    # Run checks again on the latest saved run of a site, offline (no requests):
    python audit.py https://example.com --check canonical
    python audit.py https://example.com --check jsonld,meta_headings --page https://example.com/about

    # After a fix: run the check behind a finding or recommendation again on the live site:
    python audit.py https://example.com --recheck access-003
    python audit.py https://example.com --recheck rec-02 --page https://example.com/faq

    # Rebuild recommendations.json and HANDOFF.md from a saved run (offline, no LLM):
    python audit.py https://example.com --handoff

Runs the crawl, the 13 technical checks and the AI tasks, then groups the findings into
prioritised recommendations, and writes pages.json, passages.json, findings.json,
recommendations.json, ai_outputs.json, run_log.json and HANDOFF.md. The AI stage needs
GROQ_API_KEY in .env; without it the run finishes with the stage marked partial.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from auditor import config, pipeline, recheck as recheck_mod, report, store
from auditor.ai.llm import LLM
from auditor.ai.stage import TASKS as AI_TASKS, run_ai_stage
from auditor.checks.base import assign_ids
from auditor.browser import LockedBrowser
from auditor.checks.registry import CHECKS, run_checks
from auditor.safe_client import SafeClient


def _merge(*count_maps: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for counts in count_maps:
        for host, methods in counts.items():
            for m, n in methods.items():
                out.setdefault(host, {})[m] = out.get(host, {}).get(m, 0) + n
    return out


def run(url: str, demo: bool, runs_root: Path, events_file: Path | None = None, quiet: bool = False,
        use_ai: bool = True, ai_tasks: list[str] | None = None) -> Path:
    max_pages = config.MAX_PAGES_DEMO if demo else config.MAX_PAGES_FULL

    def on_event(event: dict) -> None:
        if events_file:
            with events_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event) + "\n")
        if not quiet:
            count = event.get("pages_fetched", event.get("findings_raised", 0))
            print(f"[{event['stage']}] {count:>2}  {event['message']}", flush=True)

    with SafeClient() as client, LockedBrowser() as browser:
        audit = pipeline.run_audit(url, max_pages, "demo" if demo else "full", client, browser, on_event,
                                   llm=LLM() if use_ai else None, ai_tasks=ai_tasks)
    if not use_ai:
        audit.log.notes.append("AI stage not run (--no-ai)")
    run_dir = pipeline.save(audit, runs_root)
    recs = report.build(run_dir)
    on_event({"stage": "prioritise", "findings_raised": len(audit.findings),
              "message": f"{len(recs)} recommendations; HANDOFF.md written"})
    if not quiet:
        _print_summary(audit, run_dir)
        if recs or not audit.crawl.blocked:
            _print_recs(recs, run_dir)
    return run_dir


def _print_recs(recs, run_dir: Path) -> None:
    print(f"\nRecommendations ({len(recs)}), by priority = severity x reach / effort:")
    for r in recs:
        print(f"  {r.id}  {r.priority:>4g}  {r.title}  [{', '.join(r.finding_ids)}]")
    print(f"Handoff       : {run_dir / 'HANDOFF.md'}")


def _print_summary(audit: pipeline.AuditResult, run_dir: Path) -> None:
    result, log = audit.crawl, audit.log
    types = Counter(p.page_type for p in result.pages)
    rendered = sum(1 for p in result.pages if p.rendered_text is not None)
    total = _merge(log.site_requests, log.browser_requests)
    by_method: Counter[str] = Counter()
    for methods in total.values():
        by_method.update(methods)
    print()
    print(f"Pages crawled : {len(result.pages)} (rendered {rendered}); skipped {len(result.skipped)}")
    print(f"Page types    : {dict(types)}")
    if result.blocked:
        print(f"\nNOT AUDITED   : {result.blocked}.")
        print("                This is not a clean result. AI crawlers may be treated differently from ours.")
        print(f"\nSaved to      : {run_dir}")
        return
    print("Crawled       : " + ", ".join(_path(p.final_url) for p in result.pages if p.status == 200))
    print(f"robots.txt    : {result.robots.status} ({result.robots.mode}); sitemap found: {result.sitemap.get('found')}")
    llms = log.llms_txt or {}
    print(f"llms.txt      : {'present' if llms.get('present') else 'not present'} (information only)")
    print(f"Requests sent : {dict(by_method)} across {len(total)} hosts; all GET/HEAD: {log.all_methods_read_only()}")
    print(f"Blocked in browser (never sent): {len(log.browser_blocked)}")
    print()
    print(f"Findings      : {len(audit.findings)} {dict(Counter(f.area for f in audit.findings))}")
    for f in audit.findings:
        print(f"  {f.finding_id}  sev {f.severity}  {f.check:<17} {f.evidence[:110]}")
    _print_ai(log)
    if log.notes:
        print("Notes         :")
        for note in log.notes:
            print(f"  - {note}")
    print(f"\nSaved to      : {run_dir}")


def _path(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).path or "/"


def _print_ai(log) -> None:
    if log.llm_model:
        checked = sum(log.grounding_checked.values())
        dropped = sum(log.grounding_drops.values())
        print(f"LLM           : {log.llm_model}; {log.llm_calls} API calls, {log.llm_cache_hits} from cache, "
              f"{log.llm_tokens} tokens (separate from site requests)")
        print(f"Grounding     : {checked} quotes checked, {dropped} dropped {log.grounding_drops or ''}")
    for stage in log.partial_stages:
        print(f"PARTIAL       : {stage}")


def rerun_ai(url: str, runs_root: Path, run_dir: Path | None, tasks: list[str] | None = None) -> int:
    """Run the AI stage again on a saved run and update that run's files. No site requests.

    With `tasks`, only those tasks run; the saved results of the others are kept.
    """
    run_dir = run_dir or store.latest_run(runs_root, pipeline.normalise_start(url))
    if run_dir is None:
        print(f"No saved run for {url} under {runs_root}. Run an audit first.", file=sys.stderr)
        return 2
    rerun = set(tasks or AI_TASKS)
    if "buyer_questions" in rerun:
        rerun.add("faq_drafts")  # the drafts answer the buyer questions' gaps
    pages = store.load_pages(run_dir)
    log = store.load_run_log(run_dir)
    log.partial_stages = [s for s in log.partial_stages
                          if not (s.startswith("ai") and (s.startswith("ai: ") or s[3:].split(":")[0] in rerun))]
    log.notes = [n for n in log.notes if not n.startswith("AI stage not run")]
    kept = [f for f in store.load_findings(run_dir) if f.source == "technical" or f.check not in rerun]
    kept_checked = {k: v for k, v in log.grounding_checked.items() if k not in rerun}
    kept_drops = {k: v for k, v in log.grounding_drops.items() if k not in rerun}
    old = store.load_ai_outputs(run_dir)
    context = None
    for t in (old or {}).get("tasks", []):
        if t["task"] == "brand_clarity" and t["replies"]:
            context = (t["replies"][0].get("business_kind", "other"), t["replies"][0].get("brand_name", ""))
    llm = LLM()
    urls_file = run_dir / "sitemap_urls.json"
    known = json.loads(urls_file.read_text(encoding="utf-8")) if urls_file.exists() else []
    ai = run_ai_stage(pages, log, llm, lambda e: print(f"[{e['stage']}] {e['message']}", flush=True), tasks, context,
                      known_urls=known)
    findings = assign_ids(kept + ai.findings)
    outputs = ai.as_json(llm)
    if old and tasks:
        outputs["tasks"] = [t for t in old.get("tasks", []) if t["task"] not in rerun] + outputs["tasks"]
        outputs["grounding_drops"] = [d for d in old.get("grounding_drops", []) if d["task"] not in rerun] + outputs["grounding_drops"]
    if tasks:
        log.grounding_checked = {**kept_checked, **log.grounding_checked}
        log.grounding_drops = {**kept_drops, **log.grounding_drops}
    store.save_findings(run_dir, findings)
    store.save_passages(run_dir, ai.passages)
    store.save_ai_outputs(run_dir, outputs)
    store.save_run_log(run_dir, log)
    recs = report.build(run_dir)
    findings = store.load_findings(run_dir)
    print(f"Run           : {run_dir}")
    print("Crawled       : " + ", ".join(_path(p.final_url) for p in pages if p.status == 200))
    print(f"AI findings   : {sum(f.source == 'ai' for f in findings)}")
    for f in findings:
        if f.source == "ai":
            print(f"  {f.finding_id}  sev {f.severity}  {f.check:<17} {f.evidence[:150]}")
    _print_ai(log)
    _print_recs(recs, run_dir)
    return 0


def check_saved_run(url: str, checks: list[str], page: str | None, runs_root: Path, run_dir: Path | None) -> int:
    """Run named checks on a saved run, without the network. Nothing is written."""
    run_dir = run_dir or store.latest_run(runs_root, pipeline.normalise_start(url))
    if run_dir is None:
        print(f"No saved run for {url} under {runs_root}. Run an audit first.", file=sys.stderr)
        return 2
    ctx = store.load_context(run_dir)
    try:
        findings = run_checks(ctx, names=checks, url=page)
    except (KeyError, LookupError) as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    print(f"Run           : {run_dir}")
    print(f"Checks        : {', '.join(checks)}" + (f" on {page}" if page else f" on {len(ctx.pages)} pages"))
    print(f"Findings      : {len(findings)}")
    for f in findings:
        print(f"  {f.finding_id}  sev {f.severity}  {f.check:<17} {f.url}")
        print(f"      {f.evidence[:200]}")
    for note in ctx.run_log.notes:
        print(f"Note          : {note}")
    return 0


def _saved_run(url: str, runs_root: Path, run_dir: Path | None) -> Path | None:
    run_dir = run_dir or store.latest_run(runs_root, pipeline.normalise_start(url))
    if run_dir is None or not (run_dir / "pages.json").exists():
        print(f"No saved run for {url} under {runs_root}. Run an audit first.", file=sys.stderr)
        return None
    return run_dir


def build_handoff(url: str, runs_root: Path, run_dir: Path | None) -> int:
    run_dir = _saved_run(url, runs_root, run_dir)
    if run_dir is None:
        return 2
    recs = report.build(run_dir)
    print(f"Run           : {run_dir}")
    _print_recs(recs, run_dir)
    return 0


def do_recheck(url: str, target: str, runs_root: Path, run_dir: Path | None, pages: list[str], use_ai: bool) -> int:
    run_dir = _saved_run(url, runs_root, run_dir)
    if run_dir is None:
        return 2
    try:
        recheck_mod.resolve(run_dir, target)
    except LookupError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    print(f"Run           : {run_dir}")
    llm = LLM() if use_ai else None
    with SafeClient() as client, LockedBrowser() as browser:
        results = recheck_mod.run(run_dir, target, client, browser, llm, pages,
                                  emit=lambda m: print(f"[recheck] {m}", flush=True))
        sent = sum(n for counts in client.request_counts.values() for n in counts.values())
        read_only = all(m in ("GET", "HEAD") for counts in list(client.request_counts.values())
                        + list(browser.request_counts.values()) for m in counts)
    print()
    for r in results:
        print(f"  {r.finding_id:<15} {r.status.upper():<14} {r.check:<17} {r.url}")
        for ev in r.new_evidence:
            print(f"      now: {ev[:200]}")
        if r.detail:
            print(f"      note: {r.detail[:200]}")
    fixed = sum(r.status == "fixed" for r in results)
    print(f"\nFixed {fixed} of {len(results)}; requests to the site: {sent}, all GET/HEAD: {read_only}")
    if llm is not None and (llm.calls or llm.cache_hits):
        print(f"LLM           : {llm.calls} API calls, {llm.cache_hits} from cache, {llm.tokens} tokens")
    print(f"Logged to     : {run_dir / 'rechecks.jsonl'}")
    return 0 if fixed == len(results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only AI visibility audit.")
    parser.add_argument("url", help="site to audit, e.g. https://example.com")
    parser.add_argument("--demo", action="store_true",
                        help=f"crawl {config.MAX_PAGES_DEMO} pages instead of {config.MAX_PAGES_FULL}")
    parser.add_argument("--runs-dir", default="runs", type=Path, help="where run folders are written")
    parser.add_argument("--events", type=Path, help="append progress events as JSON lines to this file")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--check", help=f"run these checks (comma-separated) on the latest saved run, "
                                         f"offline. Known: {', '.join(CHECKS)}")
    parser.add_argument("--page", help="with --check: only this crawled URL; with --recheck: also fetch these "
                                       "URLs (comma-separated), e.g. the page where the fix was made")
    parser.add_argument("--run", type=Path, help="with --check, --ai-only, --recheck or --handoff: this run folder "
                                                 "instead of the latest")
    parser.add_argument("--recheck", metavar="ID", help="run the check behind a finding (access-003) or a "
                                                        "recommendation (rec-02) again on the live site")
    parser.add_argument("--handoff", action="store_true",
                        help="rebuild recommendations.json and HANDOFF.md from the saved run, offline")
    parser.add_argument("--no-ai", action="store_true", help="skip the AI stage (no LLM calls)")
    parser.add_argument("--tasks", help=f"AI tasks to run (comma-separated). Known: {', '.join(AI_TASKS)}")
    parser.add_argument("--ai-only", action="store_true",
                        help="run the AI stage again on the latest saved run, without crawling")
    args = parser.parse_args(argv)
    if args.recheck:
        pages = [u.strip() for u in (args.page or "").split(",") if u.strip()]
        return do_recheck(args.url, args.recheck, args.runs_dir, args.run, pages, use_ai=not args.no_ai)
    if args.handoff:
        return build_handoff(args.url, args.runs_dir, args.run)
    if args.check:
        names = [c.strip() for c in args.check.split(",") if c.strip()]
        return check_saved_run(args.url, names, args.page, args.runs_dir, args.run)
    tasks = [t.strip() for t in args.tasks.split(",") if t.strip()] if args.tasks else None
    unknown = set(tasks or []) - set(AI_TASKS)
    if unknown:
        parser.error(f"unknown AI task(s): {', '.join(sorted(unknown))}; known: {', '.join(AI_TASKS)}")
    if args.ai_only:
        return rerun_ai(args.url, args.runs_dir, args.run, tasks)
    if args.page or args.run:
        parser.error("--page and --run go with --check, --ai-only, --recheck or --handoff")
    run(args.url, args.demo, args.runs_dir, args.events, args.quiet, use_ai=not args.no_ai, ai_tasks=tasks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
