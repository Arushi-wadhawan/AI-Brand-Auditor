"""Recommendations and HANDOFF.md, built from a saved run folder (no network, no LLM).

The pipeline calls this right after saving a run; `audit.py <url> --handoff` calls it on any
saved run, so the report can be rebuilt after the templates or the ranking change.
"""

from __future__ import annotations

from pathlib import Path

from auditor import handoff, recommend, store
from auditor.models import Recommendation


def build(run_dir: Path) -> list[Recommendation]:
    """Write recommendations.json, HANDOFF.md and the findings' recommendation IDs."""
    findings = store.load_findings(run_dir)
    pages = store.load_pages(run_dir)
    log = store.load_run_log(run_dir)
    recs = recommend.build(findings, pages)
    store.save_findings(run_dir, findings)
    store.save_recommendations(run_dir, recs)
    text = handoff.render(recs, findings, pages, log, store.load_ai_outputs(run_dir), _relative(run_dir))
    (run_dir / "HANDOFF.md").write_text(text, encoding="utf-8")
    return recs


def _relative(run_dir: Path) -> Path:
    """The run folder as the developer would type it: relative to the working directory if possible."""
    try:
        return run_dir.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return run_dir.resolve()
