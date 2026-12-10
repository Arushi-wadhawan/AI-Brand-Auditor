"""claim_support: are the site's strong claims backed by evidence on the site?

1. One call lists up to 8 claims (superlatives, statistics, scientific, environmental,
   certification, comparative) from the home and about passages plus the passages that
   best match claim words. Each claim's quote must verify, or the claim is dropped.
2. For each claim, BM25 finds the 2 passages most likely to support it (the claim's own
   passage included: evidence often sits next to the claim). Claims go 4 to a call.
   - not supported: `claim_unsupported`, quoting the claim and naming the passages read;
   - supported: the evidence quote must verify, else it is dropped and counted, and no
     finding is raised (the model believed the site backs the claim).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from auditor import config
from auditor.ai.grounding import Drop, Grounder
from auditor.ai.llm import LLM, LLMError, LLMQuotaError, LLMUnavailable
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks.common import (TaskOutput, ai_finding, coverage, format_passages, home_page,
                                     load_prompt, read_from)
from auditor.models import Page, Passage

TASK = "claim_support"
EXTRACT = "claim_extraction"
_CLAIM_WORDS = (
    "best leading number no 1 most top award winning certified certification proven clinically "
    "tested dermatologist guaranteed percent times faster stronger longer trusted customers "
    "sustainable carbon neutral recycled plastic free organic natural eco"
)


class Claim(BaseModel):
    claim: str
    kind: Literal["superlative", "statistic", "scientific", "environmental", "certification", "comparative"]
    quote: str
    passage_id: str


class Claims(BaseModel):
    claims: list[Claim]


class Support(BaseModel):
    claim_id: str
    supported: bool
    evidence: str
    quote: str
    passage_id: str


class Supports(BaseModel):
    results: list[Support]


def select_passages(pages: list[Page], index: PassageIndex, limit: int = config.CLAIM_MAX_PASSAGES) -> list[Passage]:
    home = home_page(pages)
    about = [p.index for p in pages if p.page_type == "about" and p.status == 200]
    chosen: list[Passage] = []

    def add(p: Passage) -> None:
        if p not in chosen and len(chosen) < limit:
            chosen.append(p)

    for i in ([home.index] if home else []) + about[:1]:
        for p in [p for p in index.passages if p.page_index == i][:3]:
            add(p)
    for hit in index.search(_CLAIM_WORDS, k=limit):
        add(hit.passage)
    return chosen


def run(pages: list[Page], index: PassageIndex, llm: LLM, grounder: Grounder) -> TaskOutput:
    version, check_prompt = load_prompt(TASK)
    extract_version, extract_prompt = load_prompt(EXTRACT)
    out = TaskOutput(TASK, f"{extract_version}+{version}")
    chosen = select_passages(pages, index)
    by_index = {p.index: p for p in pages}
    if not chosen:
        out.error = "no page text to read"
        return out

    try:
        found: Claims = llm.complete(task=EXTRACT, prompt_version=extract_version, system=extract_prompt,
                                     user="Passages:\n\n" + format_passages(chosen), output=Claims)
    except LLMError as exc:
        out.error = f"{exc} (claim extraction)"
        return out
    out.replies.append(found.model_dump())

    shown = {p.id for p in chosen}
    claims: list[tuple[str, Claim, list[Passage]]] = []
    for c in found.claims[: config.CLAIM_MAX_CLAIMS]:
        if not grounder.verify(TASK, c.quote, c.passage_id, shown):
            out.results.append({"claim": c.claim, "kind": c.kind, "quote": c.quote, "passage_id": c.passage_id,
                                "status": "dropped claim: " + grounder.drops[-1].reason})
            continue
        c = c.model_copy(update={"quote": grounder.page_text(c.quote, c.passage_id),
                                 "passage_id": c.passage_id.strip()})
        own = index.by_id[c.passage_id]
        support = [own] + [h.passage for h in index.search(f"{c.claim} {c.quote}", k=config.CLAIM_PASSAGES_PER_CLAIM + 1)
                           if h.passage.id != own.id][: config.CLAIM_PASSAGES_PER_CLAIM]
        claims.append((f"c{len(claims) + 1}", c, support))

    size = config.CLAIMS_PER_CALL
    for start in range(0, len(claims), size):
        batch = claims[start : start + size]
        lines = ["Claims:"]
        passages: list[Passage] = []
        for cid, c, support in batch:
            lines.append(f'- {cid}: "{c.quote}" (passages: {", ".join(p.id for p in support)})')
            passages += [p for p in support if p not in passages]
        user = "\n".join(lines) + "\n\nPassages:\n\n" + format_passages(passages)
        try:
            reply: Supports = llm.complete(task=TASK, prompt_version=version, system=check_prompt, user=user,
                                           output=Supports)
        except LLMError as exc:
            out.error = f"{exc} (support call {start // size + 1})"
            if isinstance(exc, (LLMQuotaError, LLMUnavailable)):
                break
            continue
        out.replies.append(reply.model_dump())
        by_id = {r.claim_id.strip(): r for r in reply.results}
        batch_shown = {p.id for p in passages}
        for cid, c, support in batch:
            item = {"claim_id": cid, "claim": c.claim, "kind": c.kind, "quote": c.quote,
                    "passage_id": c.passage_id.strip(), "passages": [p.id for p in support]}
            r = by_id.get(cid)
            if r is None:
                grounder.drops.append(Drop(TASK, "", "", f"no entry for claim {cid}"))
                item["status"] = "dropped: model gave no answer"
            elif not r.supported:
                item["status"] = "not supported"
                own = index.by_id[item["passage_id"]]
                cov = coverage(pages, support)
                evidence = (f'The site claims "{c.quote}" ({c.kind}). No evidence for it in the passages read '
                            f'({len(cov["crawled_pages"])} pages crawled, listed in observed.crawled_pages): '
                            f'{read_from(support)}.')
                out.findings.append(ai_finding(
                    TASK, by_index[own.page_index], evidence,
                    {"claim": c.claim, "kind": c.kind, "quote": c.quote, **cov},
                    model=llm.model, prompt_version=out.prompt_version, passage_id=own.id))
            elif grounder.verify(TASK, r.quote, r.passage_id, batch_shown):
                item.update(status="supported", evidence=r.evidence,
                            evidence_quote=grounder.page_text(r.quote, r.passage_id),
                            evidence_passage_id=r.passage_id.strip())
            else:
                item.update(status="dropped: " + grounder.drops[-1].reason, evidence=r.evidence,
                            evidence_quote=r.quote, evidence_passage_id=r.passage_id)
            out.results.append(item)
    return out
