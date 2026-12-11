"""The AI stage: passages, then the AI tasks, with grounding and graceful degradation.

Any LLM failure (no key, quota spent, invalid replies) marks the stage partial in the run
log; the technical findings and the rest of the run are unaffected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from auditor.ai import passages as passages_mod
from auditor.ai.grounding import Grounder
from auditor.ai.llm import LLM, LLMError
from auditor.ai.tasks import brand_clarity, buyer_questions, claim_support, fact_consistency, faq_drafts
from auditor.ai.tasks.common import TaskOutput, load_prompt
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


TASKS = ("brand_clarity", "buyer_questions", "fact_consistency", "claim_support")


def run_ai_stage(pages: list[Page], log: RunLog, llm: LLM, emit: Callable[[dict], None] | None = None,
                 tasks: list[str] | None = None, brand_context: tuple[str, str] | None = None,
                 known_urls: list[str] | None = None) -> AIStageResult:
    """Run the AI tasks (all four unless `tasks` names some) on the pages' passages.

    brand_context is (business kind, brand name) from an earlier brand_clarity run, used
    when brand_clarity itself is not run again. known_urls (the sitemap's URLs) tell buyer
    questions which pages exist but were not crawled.
    """
    emit = emit or (lambda e: None)
    wanted = [t for t in TASKS if tasks is None or t in tasks]
    unknown = set(tasks or []) - set(TASKS)
    if unknown:
        raise KeyError(f"unknown AI task(s): {', '.join(sorted(unknown))}; known: {', '.join(TASKS)}")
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

    kind, brand = brand_context or ("other", "")
    for task in wanted:
        if task == "brand_clarity":
            try:
                out, kind, brand = brand_clarity.run(pages, index, llm, grounder)
            except LLMError as exc:
                out = TaskOutput(task, load_prompt(task)[0], error=str(exc))
        elif llm.blocked is not None:
            # No key, or the quota is spent: the task is not run, rather than run on the
            # wrong question set or reported from the calls that need no model.
            out = TaskOutput(task, load_prompt(task)[0], error=f"not run: {llm.blocked}")
        else:
            out = _run(task, pages, index, llm, grounder, kind, brand, known_urls)
        result.outputs.append(out)
        _report(out, emit)

    # Drafts for the handoff: one call, only when buyer questions found gaps.
    if any(o.task == "buyer_questions" and o.findings for o in result.outputs) and llm.blocked is None:
        drafts = faq_drafts.run([f for o in result.outputs for f in o.findings], index, llm, brand, kind)
        if drafts is not None:
            result.outputs.append(drafts)
            _report(drafts, emit)

    log.notes = [n for n in log.notes if not n.startswith("location:")]
    for o in result.outputs:
        log.notes += [f"location: {r['unverified']}" for r in o.results if r.get("unverified")]
        result.findings += o.findings
        if o.error:
            log.partial_stages.append(f"ai:{o.task}: {o.error}")
    log.llm_calls = llm.calls
    log.llm_cache_hits = llm.cache_hits
    log.llm_tokens = llm.tokens
    log.grounding_drops = grounder.drop_counts()
    log.grounding_checked = dict(grounder.checked)
    return result


def _run(task, pages, index, llm, grounder, kind, brand, known_urls=None) -> TaskOutput:
    if task == "buyer_questions":
        return buyer_questions.run(pages, index, llm, grounder, kind, known_urls)
    if task == "fact_consistency":
        return fact_consistency.run(pages, index, llm, grounder, brand)
    return claim_support.run(pages, index, llm, grounder)


def _report(out: TaskOutput, emit: Callable[[dict], None]) -> None:
    status = f"partial: {out.error}" if out.error else "done"
    emit({"stage": "ai", "findings_raised": len(out.findings), "message": f"{out.task} {status}"})

