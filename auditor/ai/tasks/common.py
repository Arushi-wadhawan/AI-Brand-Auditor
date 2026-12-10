"""Shared by the AI tasks: prompt files, passage formatting, finding construction."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from auditor.checks.base import new_finding
from auditor.models import Finding, Page, Passage

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


@cache
def load_prompt(name: str) -> tuple[str, str]:
    """(version, text) of prompts/<name>.txt; the first line is 'version: <name>/<n>'.

    Changing a prompt means bumping its version, which invalidates only that task's cache.
    """
    first, _, body = (PROMPTS_DIR / f"{name}.txt").read_text(encoding="utf-8").partition("\n")
    if not first.startswith("version:"):
        raise ValueError(f"prompts/{name}.txt must start with 'version: {name}/<n>'")
    return first.removeprefix("version:").strip(), body.strip()


def format_passages(passages: list[Passage]) -> str:
    return "\n\n".join(f"[{p.id}] ({p.url})\n{p.text}" for p in passages)


@dataclass
class TaskOutput:
    """What one task produced: findings, plus everything needed to audit the AI's work."""

    task: str
    prompt_version: str
    findings: list[Finding] = field(default_factory=list)
    replies: list[dict[str, Any]] = field(default_factory=list)  # validated model replies
    results: list[dict[str, Any]] = field(default_factory=list)  # per item: grounded, dropped, finding
    error: str | None = None


def ai_finding(task: str, page: Page, evidence: str, observed: dict, *, model: str, prompt_version: str,
               severity: int | None = None, passage_id: str | None = None) -> Finding:
    f = new_finding(task, page.final_url, evidence, observed, fetched_at=page.fetched_at,
                    page_hash=page.page_hash, severity=severity)
    f.model = model
    f.prompt_version = prompt_version
    f.passage_id = passage_id
    return f


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def read_from(passages: list[Passage]) -> str:
    """'/ (p-0-1, p-0-2); /pages/our-story (p-2-1)': the passages read, grouped by page."""
    by_url: dict[str, list[str]] = {}
    for p in passages:
        by_url.setdefault(p.url, []).append(p.id)
    return "; ".join(f"{path_of(u)} ({', '.join(ids)})" for u, ids in by_url.items())


def coverage(pages: list[Page], passages: list[Passage]) -> dict[str, Any]:
    """What the task could have read, for checking a 'not stated' or 'not answered' verdict:
    the pages read, and every crawled page (an answer may be on a page not crawled)."""
    return {
        "pages_read": list(dict.fromkeys(p.url for p in passages)),
        "passages_read": [p.id for p in passages],
        "crawled_pages": [p.final_url for p in pages if p.status == 200],
    }


def home_page(pages: list[Page]) -> Page | None:
    ok = [p for p in pages if p.status == 200]
    return next((p for p in ok if p.page_type == "home"), ok[0] if ok else None)
