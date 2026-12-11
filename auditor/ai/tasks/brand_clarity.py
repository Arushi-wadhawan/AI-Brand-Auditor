"""brand_clarity: does the site say what the brand offers, to whom, and where? (1 call)

Reads the home and about passages, plus the passages that best match words about place
and audience. Each part the model says is stated must come with a verified quote. A part
whose quote fails is dropped and counted: the model believed it was stated, so it is not
reported missing either. A `brand_unclear` finding lists the parts that are not stated.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from auditor import config
from auditor.ai.grounding import Grounder
from auditor.ai.llm import LLM
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks.common import (TaskOutput, ai_finding, coverage, format_passages, home_page,
                                     load_prompt, read_from)
from auditor.models import Page, Passage

TASK = "brand_clarity"
PARTS = ("what", "who_for", "where")
PART_WORDS = {"what": "what it offers", "who_for": "who it is for", "where": "where it operates"}
_SEARCHES = (
    "about us who we are our story what we do",
    "for customers designed for made for people teams businesses",
    "based in located headquartered ship deliver serve countries cities nationwide international worldwide online",
)


class Statement(BaseModel):
    stated: bool
    answer: str
    quote: str
    passage_id: str


class BrandClarity(BaseModel):
    brand_name: str
    what: Statement
    who_for: Statement
    where: Statement
    business_kind: Literal["products", "software", "services", "content", "other"]
    draft_summary: str


def select_passages(pages: list[Page], index: PassageIndex, limit: int = config.BRAND_CLARITY_MAX_PASSAGES) -> list[Passage]:
    """Home first, then about, then search hits; no repeats, at most `limit`."""
    home = home_page(pages)
    about = [p.index for p in pages if p.page_type == "about" and p.status == 200]
    chosen: list[Passage] = []

    def add(p: Passage) -> None:
        if p not in chosen and len(chosen) < limit:
            chosen.append(p)

    by_page = lambda i: [p for p in index.passages if p.page_index == i]  # noqa: E731
    for p in by_page(home.index)[:6] if home else []:
        add(p)
    for i in about[:1]:
        for p in by_page(i)[:3]:
            add(p)
    for query in _SEARCHES:
        for hit in index.search(query, k=2):
            add(hit.passage)
    if home:
        for p in by_page(home.index)[6:]:
            add(p)
    return chosen


def _sent_elsewhere(home: Page) -> bool:
    from auditor.crawler import home_redirect_of, origin_of

    return home_redirect_of(home, origin_of(home.url)) is not None


def run(pages: list[Page], index: PassageIndex, llm: LLM, grounder: Grounder) -> tuple[TaskOutput, str, str]:
    """The task output, the business kind (picks the buyer questions) and the brand name
    (stripped from product names when facts are compared)."""
    version, prompt = load_prompt(TASK)
    out = TaskOutput(TASK, version)
    home = home_page(pages)
    chosen = select_passages(pages, index)
    if home is None or not chosen:
        out.error = "no page text to read"
        return out, "other", ""

    user = "Passages:\n\n" + format_passages(chosen)
    reply: BrandClarity = llm.complete(task=TASK, prompt_version=version, system=prompt, user=user, output=BrandClarity)
    out.replies.append(reply.model_dump())
    shown = {p.id for p in chosen}

    missing: list[str] = []
    grounded: dict[str, dict] = {}
    for part in PARTS:
        st: Statement = getattr(reply, part)
        item = {"part": part, "passages": sorted(shown), "stated": st.stated, "answer": st.answer, "quote": st.quote, "passage_id": st.passage_id}
        if not st.stated:
            missing.append(part)
            item["status"] = "not stated"
        elif grounder.verify(TASK, st.quote, st.passage_id, shown):
            grounded[part] = {"answer": st.answer, "quote": grounder.page_text(st.quote, st.passage_id),
                              "passage_id": st.passage_id.strip(),
                              "url": index.by_id[st.passage_id.strip()].url}
            item["status"] = "grounded"
            if part == "where" and grounded[part]["url"] == home.final_url and _sent_elsewhere(home):
                # The site may have picked this page from our location, so it can name one city
                # of many. The quote is real; that it covers the whole brand is not known.
                item["unverified"] = grounded[part]["unverified"] = (
                    f'"{st.answer}" comes from {home.final_url}, which the site redirected us to, so it may not '
                    "cover everywhere the brand operates")
        else:
            item["status"] = "dropped: " + (grounder.drops[-1].reason if grounder.drops else "quote not verified")
        out.results.append(item)

    if missing:
        words = ", ".join(PART_WORDS[m] for m in missing)
        cov = coverage(pages, chosen)
        evidence = (f"None of the {len(chosen)} passages read states {words}. "
                    f"Read from {len(cov['pages_read'])} of {len(cov['crawled_pages'])} crawled pages "
                    f"(all listed in observed.crawled_pages): {read_from(chosen)}.")
        finding = ai_finding(
            TASK, home, evidence,
            {"missing": missing, "stated": grounded, "brand_name": reply.brand_name,
             "business_kind": reply.business_kind, **cov, "draft_summary": reply.draft_summary},
            model=llm.model, prompt_version=version,
            severity=3 if "what" in missing else 2,
        )
        out.findings.append(finding)
        out.results.append({"finding": True, "missing": missing})
    return out, reply.business_kind, reply.brand_name
