"""Command line entry point.

    python audit.py https://example.com            # full mode, up to 25 pages
    python audit.py https://example.com --demo     # demo mode, up to 10 pages

    # Run checks again on the latest saved run of a site, offline (no requests):
    python audit.py https://example.com --check canonical
    python audit.py https://example.com --check jsonld,meta_headings --page https://example.com/about

Runs the crawl and the 13 technical checks and writes pages.json, findings.json and
run_log.json. AI analysis, recommendations and --recheck arrive on later days.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from auditor import config, pipeline, store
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


def run(url: str, demo: bool, runs_root: Path, events_file: Path | None = None, quiet: bool = False) -> Path:
    max_pages = config.MAX_PAGES_DEMO if demo else config.MAX_PAGES_FULL

    def on_event(event: dict) -> None:
        if events_file:
            with events_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event) + "\n")
        if not quiet:
            count = event.get("pages_fetched", event.get("findings_raised", 0))
            print(f"[{event['stage']}] {count:>2}  {event['message']}", flush=True)

    with SafeClient() as client, LockedBrowser() as browser:
        audit = pipeline.run_audit(url, max_pages, "demo" if demo else "full", client, browser, on_event)
    run_dir = pipeline.save(audit, runs_root)
    if not quiet:
        _print_summary(audit, run_dir)
    return run_dir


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
    print(f"robots.txt    : {result.robots.status} ({result.robots.mode}); sitemap found: {result.sitemap.get('found')}")
    llms = log.llms_txt or {}
    print(f"llms.txt      : {'present' if llms.get('present') else 'not present'} (information only)")
    print(f"Requests sent : {dict(by_method)} across {len(total)} hosts; all GET/HEAD: {log.all_methods_read_only()}")
    print(f"Blocked in browser (never sent): {len(log.browser_blocked)}")
    print()
    print(f"Findings      : {len(audit.findings)} {dict(Counter(f.area for f in audit.findings))}")
    for f in audit.findings:
        print(f"  {f.finding_id}  sev {f.severity}  {f.check:<17} {f.evidence[:110]}")
    if log.notes:
        print("Notes         : " + " | ".join(log.notes))
    print(f"\nSaved to      : {run_dir}")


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
    parser.add_argument("--page", help="with --check: only this crawled URL")
    parser.add_argument("--run", type=Path, help="with --check: this run folder instead of the latest")
    args = parser.parse_args(argv)
    if args.check:
        names = [c.strip() for c in args.check.split(",") if c.strip()]
        return check_saved_run(args.url, names, args.page, args.runs_dir, args.run)
    if args.page or args.run:
        parser.error("--page and --run go with --check")
    run(args.url, args.demo, args.runs_dir, args.events, args.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
