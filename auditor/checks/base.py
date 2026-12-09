"""What every check receives, and how findings are built and numbered."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from auditor import config
from auditor.finding_types import type_for
from auditor.models import Finding, Page, RunLog
from auditor.robots import Robots
from auditor.safe_client import SafeClient

_EVIDENCE_MAX = 500


@dataclass
class CheckContext:
    origin: str
    pages: list[Page]
    robots: Robots
    sitemap: dict
    sitemap_urls: list[str]
    run_log: RunLog
    client: SafeClient | None = None  # None when re-reading a saved run: network checks are skipped

    def live_pages(self) -> list[Page]:
        """Pages that answered 2xx/3xx with HTML: the public pages checks look at."""
        return [p for p in self.pages if p.status is not None and p.status < 400 and p.raw_html]

    def key_pages(self, limit: int = config.MAX_AGENT_KEY_PAGES) -> list[Page]:
        """Home, the first product (else pricing) page, and about/contact; filled up from other pages.

        Only pages our own crawler got with status 200 and text, so they serve as a baseline.
        """
        ok = [p for p in self.live_pages() if p.status == 200 and p.raw_text]
        chosen: list[Page] = []
        for wanted in (("home",), ("product", "pricing"), ("about",)):
            for ptype in wanted:
                match = next((p for p in ok if p.page_type == ptype and p not in chosen), None)
                if match:
                    chosen.append(match)
                    break
        for p in ok:
            if len(chosen) >= limit:
                break
            if p not in chosen:
                chosen.append(p)
        return chosen[:limit]


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def new_finding(
    check: str,
    url: str,
    evidence: str,
    observed: dict[str, Any],
    *,
    fetched_at: str | None,
    page_hash: str | None = None,
    severity: int | None = None,
    heuristic: bool = False,
) -> Finding:
    """Build a finding; type, area, severity and effort come from finding_types unless overridden."""
    ft = type_for(check)
    evidence = evidence if len(evidence) <= _EVIDENCE_MAX else evidence[: _EVIDENCE_MAX - 1] + "…"
    return Finding(
        finding_id="",  # assigned once all checks have run
        source=ft.source,
        check=check,
        finding_type=ft.name,
        area=ft.area,
        url=url,
        evidence=evidence,
        observed=observed,
        fetched_at=fetched_at or "",
        page_hash=page_hash,
        severity=severity or ft.severity,
        effort=ft.effort,
        heuristic=heuristic,
    )


def assign_ids(findings: list[Finding]) -> list[Finding]:
    """<area>-<nnn>, numbered in run order, unique within the run."""
    counters: dict[str, int] = {}
    for f in findings:
        counters[f.area] = counters.get(f.area, 0) + 1
        f.finding_id = f"{f.area}-{counters[f.area]:03d}"
    return findings
