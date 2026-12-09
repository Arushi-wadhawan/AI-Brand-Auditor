"""Check name -> function. run_checks runs them in order and numbers the findings.

Understand and Cite checks are added on Day 3. --recheck (Day 6) runs one check by name.
"""

from __future__ import annotations

from typing import Callable

from auditor.checks import access
from auditor.checks.base import CheckContext, assign_ids
from auditor.models import Finding

CheckFn = Callable[[CheckContext], list[Finding]]

ACCESS_CHECKS: dict[str, CheckFn] = {
    "robots_ai_agents": access.robots_ai_agents,
    "fetch_as_agent": access.fetch_as_agent,
    "js_dependency": access.js_dependency,
    "robots_meta": access.robots_meta,
    "sitemap": access.sitemap,
}

CHECKS: dict[str, CheckFn] = {**ACCESS_CHECKS}

# Steps that record information in the run log but never raise findings.
INFO_STEPS: dict[str, Callable[[CheckContext], None]] = {
    "llms_txt": access.llms_txt_info,
}


def run_checks(ctx: CheckContext, names: list[str] | None = None, on_event=None) -> list[Finding]:
    emit = on_event or (lambda e: None)
    findings: list[Finding] = []
    for name, fn in CHECKS.items():
        if names and name not in names:
            continue
        try:
            found = fn(ctx)
        except Exception as exc:  # noqa: BLE001 - one broken check must not lose the others' findings
            ctx.run_log.notes.append(f"check {name} failed: {type(exc).__name__}: {str(exc)[:200]}")
            ctx.run_log.partial_stages.append(f"technical_checks:{name}")
            found = []
        findings.extend(found)
        emit({"stage": "technical_checks", "findings_raised": len(findings),
              "message": f"{name}: {len(found)} finding(s)"})
    if not names:
        for name, step in INFO_STEPS.items():
            try:
                step(ctx)
            except Exception as exc:  # noqa: BLE001
                ctx.run_log.notes.append(f"{name} failed: {type(exc).__name__}")
    return assign_ids(findings)
