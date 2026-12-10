"""fact_consistency: do the site's pages give the same value for the same fact? (plan 5.7)

1. Extract facts {entity, variant, attribute, value, unit, quote, passage_id} from the
   passages that contain a number, a few pages per call (at most FACT_MAX_CALLS calls).
   Each fact's quote must verify, and its value must appear in the quote; otherwise the
   fact is dropped and counted.
2. Group facts by normalised entity, variant and attribute. Flag a group when two facts
   from different pages differ: numbers by more than 1% in the same unit and currency,
   text when the values share no words.

Only facts from different pages are compared: a page showing a sale price next to the
original price is not a conflict. Pages are read product and pricing first.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from auditor import config
from auditor.ai import normalise as norm
from auditor.ai.grounding import Drop, Grounder, normalise
from auditor.ai.llm import LLM, LLMError, LLMQuotaError, LLMUnavailable
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks.common import TaskOutput, ai_finding, format_passages, load_prompt
from auditor.models import Page, Passage

TASK = "fact_consistency"
PAGE_ORDER = ("product", "pricing", "category", "home", "faq", "about", "other", "blog")
TEXT_ATTRIBUTES = {"country_of_origin", "material"}
Attribute = Literal[
    "price", "sale_price", "original_price", "discount", "volume", "weight", "size", "dimensions",
    "capacity", "power", "battery_life", "warranty", "delivery_time", "return_window",
    "free_shipping_threshold", "trial_length", "rating", "review_count", "customer_count",
    "founded_year", "country_of_origin", "material", "other",
]
_DIGIT = re.compile(r"\d")


class Fact(BaseModel):
    entity: str
    variant: str
    attribute: Attribute
    value: str
    unit: str
    quote: str
    passage_id: str


class Facts(BaseModel):
    facts: list[Fact]


def batches(pages: list[Page], index: PassageIndex,
            words_per_call: int = config.FACT_WORDS_PER_CALL,
            max_calls: int = config.FACT_MAX_CALLS) -> list[list[Passage]]:
    """Passages with a number, product and pricing pages first, packed into calls."""
    rank = {t: i for i, t in enumerate(PAGE_ORDER)}
    order = sorted((p for p in pages if p.status == 200), key=lambda p: (rank.get(p.page_type, 99), p.index))
    out: list[list[Passage]] = []
    current: list[Passage] = []
    count = 0
    for page in order:
        for passage in (p for p in index.passages if p.page_index == page.index and _DIGIT.search(p.text)):
            n = len(passage.text.split())
            if current and count + n > words_per_call:
                out.append(current)
                current, count = [], 0
                if len(out) == max_calls:
                    return out
            current.append(passage)
            count += n
    if current and len(out) < max_calls:
        out.append(current)
    return out


def value_in_quote(fact: Fact) -> bool:
    """The value must be in the quote: its digits for a number, its words for text."""
    quote = normalise(fact.quote)
    digits = re.findall(r"\d+", fact.value.replace(",", ""))
    if digits:
        compact = re.sub(r"(?<=\d)[,\s](?=\d)", "", quote)
        return all(d in compact for d in digits)
    key = norm.text_key(fact.value)
    return bool(key) and key in norm.text_key(fact.quote)


def _path(url: str) -> str:
    return urlsplit(url).path or "/"


def _differ(attribute: str, a: dict, b: dict) -> bool:
    if attribute in TEXT_ATTRIBUTES:
        return norm.texts_differ(a["value"], b["value"])
    qa, qb = a["quantity"], b["quantity"]
    if qa is None or qb is None:
        return False
    return norm.numbers_differ(qa, qb) is True


def conflicts(facts: list[dict], brand: str = "") -> list[list[dict]]:
    """Groups of facts (one per distinct value) that disagree across pages.

    Each fact dict has entity, variant, attribute, value, unit, quote, passage_id, url.
    """
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for f in facts:
        if f["attribute"] == "other":
            continue
        key = (norm.entity_key(f["entity"], brand), norm.variant_key(f["variant"], brand), f["attribute"])
        if not key[0]:
            continue
        f = dict(f, quantity=None if f["attribute"] in TEXT_ATTRIBUTES else norm.parse_quantity(f["value"], f["unit"]))
        groups.setdefault(key, []).append(f)

    found = []
    for (_, _, attribute), group in groups.items():
        classes: list[list[dict]] = []  # facts that agree with each other
        for f in group:
            home = next((c for c in classes if not _differ(attribute, c[0], f)), None)
            if home is None:
                classes.append([f])
            else:
                home.append(f)
        if len(classes) < 2:
            continue
        cross_page = any(
            a["url"] != b["url"] and _differ(attribute, a, b)
            for i, ca in enumerate(classes) for cb in classes[i + 1:] for a in ca for b in cb
        )
        if cross_page:
            found.append([c[0] for c in classes])
    return found


def _describe(fact: dict) -> str:
    value = f'{fact["value"]} {fact["unit"]}'.strip()
    return f'{value} on {_path(fact["url"])} ("{fact["quote"]}")'


def run(pages: list[Page], index: PassageIndex, llm: LLM, grounder: Grounder, brand: str = "") -> TaskOutput:
    version, prompt = load_prompt(TASK)
    out = TaskOutput(TASK, version)
    by_index = {p.index: p for p in pages}
    calls = batches(pages, index)
    grounded: list[dict] = []
    for n, batch in enumerate(calls, start=1):
        user = "Passages:\n\n" + format_passages(batch)
        try:
            reply: Facts = llm.complete(task=TASK, prompt_version=version, system=prompt, user=user, output=Facts)
        except LLMError as exc:
            out.error = f"{exc} (call {n} of {len(calls)})"
            if isinstance(exc, (LLMQuotaError, LLMUnavailable)):
                break
            continue
        out.replies.append(reply.model_dump())
        shown = {p.id for p in batch}
        for fact in reply.facts:
            item = fact.model_dump()
            if not grounder.verify(TASK, fact.quote, fact.passage_id, shown):
                item["status"] = "dropped: " + grounder.drops[-1].reason
            elif not value_in_quote(fact):
                grounder.drops.append(Drop(TASK, fact.passage_id, fact.quote[:300], "value not in the quote"))
                item["status"] = "dropped: value not in the quote"
            else:
                item["status"] = "grounded"
                item["quote"] = grounder.page_text(fact.quote, fact.passage_id)
                item["passage_id"] = fact.passage_id.strip()
                item["url"] = index.by_id[item["passage_id"]].url
                grounded.append(item)
            out.results.append(item)

    for group in conflicts(grounded, brand):
        first = group[0]
        variant = f' ({first["variant"]})' if first["variant"] else ""
        label = first["attribute"].replace("_", " ")
        evidence = f'{first["entity"]}{variant}, {label}: ' + " but ".join(_describe(f) for f in group[:3])
        page = by_index[index.by_id[first["passage_id"]].page_index]
        observed = {
            "entity": first["entity"], "variant": first["variant"], "attribute": first["attribute"],
            "values": [{k: f[k] for k in ("value", "unit", "quote", "passage_id", "url")} for f in group],
        }
        out.findings.append(ai_finding(TASK, page, evidence, observed, model=llm.model,
                                       prompt_version=version, passage_id=first["passage_id"]))
        out.results.append({"conflict": True, **observed})
    return out
