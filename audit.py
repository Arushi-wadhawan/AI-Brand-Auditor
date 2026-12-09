"""Command line entry point.

    python audit.py https://example.com            # full mode, up to 25 pages
    python audit.py https://example.com --demo     # demo mode, up to 10 pages

Day 1 runs the crawl stage only and writes pages.json and run_log.json.
Checks, AI analysis, recommendations and --recheck arrive on later days.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from auditor import config
from auditor.browser import LockedBrowser
from auditor.crawler import crawl, normalise_start, now_iso
from auditor.models import RunLog
from auditor.safe_client import SafeClient
from auditor import store


def _merge(*count_maps: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for counts in count_maps:
        for host, methods in counts.items():
            for m, n in methods.items():
                out.setdefault(host, {})[m] = out.get(host, {}).get(m, 0) + n
    return out


def run(url: str, demo: bool, runs_root: Path, events_file: Path | None = None, quiet: bool = False) -> Path:
    start_url = normalise_start(url)
    max_pages = config.MAX_PAGES_DEMO if demo else config.MAX_PAGES_FULL
    started = datetime.now()
    log = RunLog(site=start_url, start_url=start_url, mode="demo" if demo else "full",
                 max_pages=max_pages, started_at=now_iso())

    def on_event(event: dict) -> None:
        if events_file:
            with events_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event) + "\n")
        if not quiet:
            print(f"[{event['stage']}] {event.get('pages_fetched', 0):>2}  {event['message']}", flush=True)

    with SafeClient() as client, LockedBrowser() as browser:
        result = crawl(start_url, max_pages, client, browser, on_event=on_event)
        log.site_requests = client.request_counts
        log.browser_requests = browser.request_counts
        log.browser_blocked = browser.blocked
        log.browser_skipped_resources = browser.skipped_resources

    log.robots = result.robots.summary()
    log.sitemap = result.sitemap
    log.crawl_skipped = result.skipped
    log.finished_at = now_iso()

    run_dir = store.new_run_dir(runs_root, result.origin, started)
    store.save_crawl(run_dir, result)
    store.save_run_log(run_dir, log)

    if not quiet:
        _print_summary(result, log, run_dir)
    return run_dir


def _print_summary(result, log: RunLog, run_dir: Path) -> None:
    from collections import Counter

    types = Counter(p.page_type for p in result.pages)
    rendered = sum(1 for p in result.pages if p.rendered_text is not None)
    total = _merge(log.site_requests, log.browser_requests)
    by_method = Counter()
    for methods in total.values():
        by_method.update(methods)
    print()
    print(f"Pages crawled : {len(result.pages)} (rendered {rendered}); skipped {len(result.skipped)}")
    print(f"Page types    : {dict(types)}")
    print(f"robots.txt    : {result.robots.status} ({result.robots.mode}); sitemap found: {result.sitemap.get('found')}")
    print(f"Requests sent : {dict(by_method)} across {len(total)} hosts; "
          f"all GET/HEAD: {log.all_methods_read_only()}")
    print(f"Blocked in browser (never sent): {len(log.browser_blocked)}")
    print(f"Saved to      : {run_dir}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only AI visibility audit (Day 1: crawl stage).")
    parser.add_argument("url", help="site to audit, e.g. https://example.com")
    parser.add_argument("--demo", action="store_true", help=f"crawl {config.MAX_PAGES_DEMO} pages instead of {config.MAX_PAGES_FULL}")
    parser.add_argument("--runs-dir", default="runs", type=Path, help="where run folders are written")
    parser.add_argument("--events", type=Path, help="append progress events as JSON lines to this file")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    run(args.url, args.demo, args.runs_dir, args.events, args.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
