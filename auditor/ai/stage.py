"""The AI stage: passages, then the AI tasks, with grounding and graceful degradation.

Any LLM failure (no key, quota spent, invalid replies) marks the stage partial in the run
log; the technical findings and the rest of the run are unaffected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from auditor.ai import passages as passages_mod
from auditor.ai.grounding import Grounder
from auditor.ai.llm import LLM, LLMError, LLMQuotaError, LLMUnavailable
from auditor.ai.tasks import brand_clarity, buyer_questions
from auditor.ai.tasks.common import TaskOutput
from auditor.models import Finding, Page, Passage, RunLog


@dataclass
class AIStageResult:
    passages: list[Passage]
    findings: list[Finding] = field(default_factory=list)
    outputs: list[TaskOutput] = field(default_factory=list)
    grounder: Grounder | None = None

    def as_json(self, llm: LLM | None) -> dict[str, Any]:
        """ai_outputs.json: every reply, what was kept or dropped, and why."""
        return {
            "model": llm.model if llm else None,
            "tasks": [
                {"task": o.task, "prompt_version": o.prompt_version, "error": o.error,
                 "replies": o.replies, "results": o.results,
                 "findings": [f.finding_id for f in o.findings]}
                for o in self.outputs
            ],
            "grounding_drops": [d.__dict__ for d in (self.grounder.drops if self.grounder else [])],
            "calls": [r.__dict__ for r in (llm.records if llm else [])],
        }


def run_ai_stage(pages: list[Page], log: RunLog, llm: LLM, emit: Callable[[dict], None] | None = None) -> AIStageResult:
    emit = emit or (lambda e: None)
    passages = passages_mod.build_passages(pages)
    result = AIStageResult(passages)
    emit({"stage": "ai", "findings_raised": 0, "message": f"{len(passages)} passages from {len({p.page_index for p in passages})} pages"})
    if not passages:
        log.partial_stages.append("ai: no page text to read")
        return result

    index = passages_mod.PassageIndex(passages)
    grounder = Grounder.of(passages)
    result.grounder = grounder
    log.llm_model = llm.model

    kind = "other"
    blocked: str | None = None  # no key or no quota: later tasks would fail the same way
    try:
        out, kind = brand_clarity.run(pages, index, llm, grounder)
    except LLMError as exc:
        out = TaskOutput(brand_clarity.TASK, brand_clarity.load_prompt(brand_clarity.TASK)[0], error=str(exc))
        if isinstance(exc, (LLMQuotaError, LLMUnavailable)):
            blocked = str(exc)
    result.outputs.append(out)
    _report(out, emit)

    if blocked:
        out = TaskOutput(buyer_questions.TASK, buyer_questions.load_prompt(buyer_questions.TASK)[0],
                         error=f"not run: {blocked}")
    else:
        out = buyer_questions.run(pages, index, llm, grounder, kind)
    result.outputs.append(out)
    _report(out, emit)

    for o in result.outputs:
        result.findings += o.findings
        if o.error:
            log.partial_stages.append(f"ai:{o.task}: {o.error}")
    log.llm_calls = llm.calls
    log.llm_cache_hits = llm.cache_hits
    log.llm_tokens = llm.tokens
    log.grounding_drops = grounder.drop_counts()
    log.grounding_checked = dict(grounder.checked)
    return result


def _report(out: TaskOutput, emit: Callable[[dict], None]) -> None:
    status = f"partial: {out.error}" if out.error else "done"
    emit({"stage": "ai", "findings_raised": len(out.findings), "message": f"{out.task} {status}"})


def skipped(log: RunLog, reason: str) -> None:
    log.partial_stages.append(f"ai: not run ({reason})")
