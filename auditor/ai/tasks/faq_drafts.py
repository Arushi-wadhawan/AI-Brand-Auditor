"""Draft FAQ answers for the buyer questions the site does not answer (handoff slot of type 13).

One call for all verified unanswered questions. The drafts go only into HANDOFF.md, marked
"Draft: check the facts before publishing"; they never become findings. They cannot be
quote-checked (the site does not answer the question, which is the point), so instead every
figure in a draft is looked for in the passages the model was shown: figures not found there
are listed next to the draft as unsupported.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from auditor.ai.llm import LLM, LLMError
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks.common import TaskOutput, format_passages, load_prompt
from auditor.models import Finding, Passage

TASK = "faq_drafts"
MAX_QUESTIONS = 12
MAX_PASSAGES = 10
_NUMBER = re.compile(r"\d[\d,.]*")


class Draft(BaseModel):
    question_id: str
    answer: str
    missing_facts: list[str]


class Drafts(BaseModel):
    drafts: list[Draft]


def unsupported_numbers(answer: str, passages: list[Passage]) -> list[str]:
    """Figures in the draft that no passage it was shown contains."""
    shown = " ".join(p.text for p in passages)
    out = []
    for n in _NUMBER.findall(answer):
        n = n.rstrip(".,")
        if n and n not in shown and n not in out:
            out.append(n)
    return out


def run(findings: list[Finding], index: PassageIndex, llm: LLM, brand: str, business_kind: str) -> TaskOutput | None:
    """None when there is nothing to draft."""
    wanted = [f for f in findings if f.check == "buyer_questions" and f.observed.get("verified", True)][:MAX_QUESTIONS]
    if not wanted:
        return None
    version, prompt = load_prompt(TASK)
    out = TaskOutput(TASK, version)
    ids: list[str] = []
    for f in findings:
        if f.check == "brand_clarity":
            ids += [v.get("passage_id") for v in (f.observed.get("stated") or {}).values() if isinstance(v, dict)]
    for f in wanted:
        ids += f.observed.get("passages_read", [])
    passages = [index.by_id[i] for i in dict.fromkeys(i for i in ids if i in index.by_id)][:MAX_PASSAGES]
    questions = "\n".join(f"- {f.observed['question_id']}: {f.observed['question']}" for f in wanted)
    user = (f"Brand: {brand or 'unknown'}\nKind of business: {business_kind}\n\nQuestions:\n{questions}\n\n"
            f"Passages:\n\n{format_passages(passages)}")
    try:
        reply: Drafts = llm.complete(task=TASK, prompt_version=version, system=prompt, user=user, output=Drafts)
    except LLMError as exc:
        out.error = str(exc)
        return out
    out.replies.append(reply.model_dump())
    by_id = {d.question_id.strip(): d for d in reply.drafts}
    for f in wanted:
        qid = f.observed["question_id"]
        d = by_id.get(qid)
        if d is None:
            out.results.append({"question_id": qid, "question": f.observed["question"], "status": "no draft"})
            continue
        out.results.append({"question_id": qid, "question": f.observed["question"], "answer": d.answer.strip(),
                            "missing_facts": d.missing_facts, "passages": [p.id for p in passages],
                            "unsupported_numbers": unsupported_numbers(d.answer, passages), "status": "draft"})
    return out
