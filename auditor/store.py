"""Run folders: runs/<site>/<timestamp>/ with JSON files and the HTML of each page."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from auditor.crawler import CrawlResult
from auditor.models import Finding, Page, Passage, Recommendation, RunLog


def site_slug(url_or_host: str) -> str:
    host = re.sub(r"^https?://", "", url_or_host).split("/")[0]
    return re.sub(r"[^a-zA-Z0-9.-]+", "_", host).strip("_").lower() or "site"


def new_run_dir(runs_root: Path, site: str, started: datetime) -> Path:
    # No colons: Windows rejects them in paths.
    stamp = started.strftime("%Y-%m-%dT%H%M%S")
    run_dir = runs_root / site_slug(site) / stamp
    n = 1
    while run_dir.exists():
        n += 1
        run_dir = runs_root / site_slug(site) / f"{stamp}-{n}"
    (run_dir / "html").mkdir(parents=True)
    return run_dir


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def save_crawl(run_dir: Path, result: CrawlResult) -> None:
    for page in result.pages:
        if page.raw_html:
            page.raw_html_file = f"html/{page.index:03d}.raw.html"
            (run_dir / page.raw_html_file).write_text(page.raw_html, encoding="utf-8")
        if page.rendered_html:
            page.rendered_html_file = f"html/{page.index:03d}.rendered.html"
            (run_dir / page.rendered_html_file).write_text(page.rendered_html, encoding="utf-8")
    _write_json(run_dir / "pages.json", [p.model_dump(mode="json") for p in result.pages])
    _write_json(run_dir / "sitemap_urls.json", result.sitemap_urls)


def save_findings(run_dir: Path, findings: list[Finding]) -> None:
    _write_json(run_dir / "findings.json", [f.model_dump(mode="json") for f in findings])


def save_recommendations(run_dir: Path, recs: list[Recommendation]) -> None:
    _write_json(run_dir / "recommendations.json", [r.model_dump(mode="json") for r in recs])


def load_recommendations(run_dir: Path) -> list[Recommendation]:
    path = run_dir / "recommendations.json"
    if not path.exists():
        return []
    return [Recommendation.model_validate(d) for d in json.loads(path.read_text(encoding="utf-8"))]


def save_passages(run_dir: Path, passages: list[Passage]) -> None:
    _write_json(run_dir / "passages.json", [p.model_dump(mode="json") for p in passages])


def load_passages(run_dir: Path) -> list[Passage]:
    path = run_dir / "passages.json"
    if not path.exists():
        return []
    return [Passage.model_validate(d) for d in json.loads(path.read_text(encoding="utf-8"))]


def save_ai_outputs(run_dir: Path, data: dict) -> None:
    _write_json(run_dir / "ai_outputs.json", data)


def load_ai_outputs(run_dir: Path) -> dict | None:
    path = run_dir / "ai_outputs.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def load_findings(run_dir: Path) -> list[Finding]:
    path = run_dir / "findings.json"
    if not path.exists():
        return []
    return [Finding.model_validate(d) for d in json.loads(path.read_text(encoding="utf-8"))]


def save_run_log(run_dir: Path, log: RunLog) -> None:
    _write_json(run_dir / "run_log.json", log.model_dump(mode="json"))


def load_pages(run_dir: Path) -> list[Page]:
    pages = [Page.model_validate(d) for d in json.loads((run_dir / "pages.json").read_text(encoding="utf-8"))]
    for p in pages:
        if p.raw_html_file:
            p.raw_html = (run_dir / p.raw_html_file).read_text(encoding="utf-8")
        if p.rendered_html_file:
            p.rendered_html = (run_dir / p.rendered_html_file).read_text(encoding="utf-8")
    return pages


def latest_run(runs_root: Path, site: str) -> Path | None:
    site_dir = runs_root / site_slug(site)
    runs = sorted(d for d in site_dir.glob("*") if (d / "pages.json").exists()) if site_dir.exists() else []
    return runs[-1] if runs else None


def load_run_log(run_dir: Path) -> RunLog:
    return RunLog.model_validate(json.loads((run_dir / "run_log.json").read_text(encoding="utf-8")))


def load_context(run_dir: Path):
    """A saved run as a CheckContext, for running checks again without the network.

    client is None, so checks that must fetch (fetch_as_agent) record a skip instead.
    """
    from auditor.checks.base import CheckContext
    from auditor.crawler import origin_of
    from auditor.robots import Robots

    log = load_run_log(run_dir)
    urls_file = run_dir / "sitemap_urls.json"
    return CheckContext(
        origin=origin_of(log.start_url),
        pages=load_pages(run_dir),
        robots=Robots.from_summary(log.robots),
        sitemap=log.sitemap,
        sitemap_urls=json.loads(urls_file.read_text(encoding="utf-8")) if urls_file.exists() else [],
        run_log=log,
        client=None,
    )
