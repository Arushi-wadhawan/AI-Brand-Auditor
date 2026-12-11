"""Day 5: fact consistency (with normalisation), claim support, and the evals tools."""

from __future__ import annotations

import json
import re

import pytest

from auditor.ai import normalise as norm
from auditor.ai.grounding import Grounder
from auditor.ai.passages import PassageIndex, build_passages
from auditor.ai.stage import TASKS, run_ai_stage
from auditor.ai.tasks import claim_support, fact_consistency
from auditor.ai.tasks.fact_consistency import Fact, conflicts, value_in_quote
from auditor.models import Page, Passage, RunLog
from tests.test_ai import NOW, make_llm, page

# -- normalisation (plan 5.7) -------------------------------------------------------------


@pytest.mark.parametrize("a,b", [
    (("₹499", ""), ("Rs. 499", "")),
    (("₹499 incl. of all taxes", ""), ("499", "INR")),
    (("Rs 1,499/-", ""), ("₹1499", "")),
    (("1.5", "l"), ("1500", "ml")),
    (("2 years", ""), ("24", "months")),
    (("two years", ""), ("2 yrs", "")),
    (("12", "inch"), ("30.48", "cm")),
    (("$70", ""), ("70.00", "USD")),
])
def test_same_value_written_differently_agrees(a, b):
    assert norm.numbers_differ(norm.parse_quantity(*a), norm.parse_quantity(*b)) is False


def test_different_prices_differ_and_one_percent_is_tolerated():
    assert norm.numbers_differ(norm.parse_quantity("₹499"), norm.parse_quantity("₹549")) is True
    assert norm.numbers_differ(norm.parse_quantity("$100"), norm.parse_quantity("$100.90")) is False


@pytest.mark.parametrize("a,b", [("₹499", "$499"), ("50 ml", "50 g"), ("2 years", "2 kg")])
def test_different_currencies_or_units_are_not_compared(a, b):
    assert norm.numbers_differ(norm.parse_quantity(a), norm.parse_quantity(b)) is None


@pytest.mark.parametrize("value", ["₹499 - ₹999", "3-5 days", "Free", ""])
def test_ranges_and_wordless_values_are_not_one_quantity(value):
    assert norm.parse_quantity(value) is None


def test_entity_and_variant_keys():
    assert norm.entity_key("Acme® Steel Kettle!", "Acme") == norm.entity_key("steel kettle", "Acme") == "steel kettle"
    assert norm.entity_key("Men's Runner", "") == "men runner"
    assert norm.variant_key("None") == norm.variant_key("") == ""
    assert norm.variant_key("50 ml") != norm.variant_key("200 ml")


def test_text_values():
    assert not norm.texts_differ("Made in India", "India")
    assert norm.texts_differ("India", "China")


# -- conflicts ----------------------------------------------------------------------------

def fact(entity, attribute, value, url, variant="", unit="", n=1):
    return {"entity": entity, "variant": variant, "attribute": attribute, "value": value, "unit": unit,
            "quote": f"{entity} {value}", "passage_id": f"p-{n}-1", "url": url}


def test_plan_examples():
    # 50 ml vs 200 ml of one product: different variants, not flagged.
    assert conflicts([fact("Face wash", "price", "₹199", "/a", "50 ml"),
                      fact("Face wash", "price", "₹499", "/b", "200 ml", n=2)]) == []
    # ₹499 vs Rs. 499: the same price, not flagged.
    assert conflicts([fact("Face wash", "price", "₹499", "/a"), fact("Face wash", "price", "Rs. 499", "/b", n=2)]) == []
    # ₹499 vs ₹549 for the same variant: flagged.
    found = conflicts([fact("Face wash", "price", "₹499", "/a", "200 ml"),
                       fact("face wash", "price", "₹549", "/b", "200 ML", n=2)])
    assert len(found) == 1 and [f["value"] for f in found[0]] == ["₹499", "₹549"]


def test_only_facts_from_different_pages_conflict():
    same_page = [fact("Runner", "price", "$70", "/p"), fact("Runner", "price", "$100", "/p")]
    assert conflicts(same_page) == []


def test_sale_and_original_price_are_separate_attributes():
    facts = [fact("Runner", "sale_price", "$70", "/a"), fact("Runner", "original_price", "$100", "/b", n=2),
             fact("Runner", "sale_price", "$70", "/b", n=2)]
    assert conflicts(facts) == []


def test_brand_name_is_ignored_and_other_attribute_never_compared():
    assert len(conflicts([fact("Acme Kettle", "warranty", "1 year", "/a"),
                          fact("Kettle", "warranty", "2 years", "/b", n=2)], brand="Acme")) == 1
    assert conflicts([fact("Kettle", "other", "1", "/a"), fact("Kettle", "other", "2", "/b", n=2)]) == []


def test_value_must_be_in_the_quote():
    base = dict(entity="Kettle", variant="", attribute="price", unit="", passage_id="p-0-1")
    assert value_in_quote(Fact(value="₹1,499", quote="Price: ₹1,499 only", **base))
    assert value_in_quote(Fact(value="₹1499", quote="Price: ₹1,499 only", **base))
    assert not value_in_quote(Fact(value="₹1,299", quote="Price: ₹1,499 only", **base))
    assert value_in_quote(Fact(value="Made in India", quote="Proudly made in India.", **{**base, "attribute": "country_of_origin"}))


# -- the fact task with a scripted model -------------------------------------------------

def _pages():
    return [
        page(0, "https://s.test/", "<h1>Acme</h1><p>Kettles for home kitchens. Since 1999.</p>", "home"),
        page(1, "https://s.test/products/steel", "<p>Steel kettle 1.5 l. Price: ₹1,499. Warranty: 2 years.</p>", "product"),
        page(2, "https://s.test/pricing", "<p>Steel kettle ₹1,299 this week. Copper kettle ₹2,499.</p>", "pricing"),
        page(3, "https://s.test/about", "<p>We are a small team who like tea.</p>", "about"),
    ]


def _ids(user: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"\[(p-\d+-\d+)\] \([^)]*\)\n(.*)", user)}


class FactModel:
    def __init__(self):
        self.calls = 0

    def __call__(self, messages, name, schema, strict):
        self.calls += 1
        shown = _ids(messages[-1]["content"])
        facts = []
        for pid, text in shown.items():
            if "Price: ₹1,499" in text:
                facts.append(dict(entity="Steel kettle", variant="", attribute="price", value="₹1,499", unit="",
                                  quote="Price: ₹1,499", passage_id=pid))
                # value not in its quote: dropped
                facts.append(dict(entity="Steel kettle", variant="", attribute="warranty", value="3 years", unit="",
                                  quote="Warranty: 2 years", passage_id=pid))
            if "₹1,299" in text:
                facts.append(dict(entity="Acme Steel Kettle", variant="", attribute="price", value="₹1,299", unit="",
                                  quote="Steel kettle ₹1,299 this week", passage_id=pid))
                # invented quote: dropped
                facts.append(dict(entity="Copper kettle", variant="", attribute="price", value="₹2,499", unit="",
                                  quote="Copper kettle now ₹2,499", passage_id=pid))
        return json.dumps({"facts": facts}), 300


def test_fact_task_flags_cross_page_conflict_and_drops_ungrounded_facts(tmp_path):
    pages = _pages()
    passages = build_passages(pages)
    index, grounder = PassageIndex(passages), Grounder.of(passages)
    model = FactModel()
    out = fact_consistency.run(pages, index, make_llm(model, tmp_path), grounder, brand="Acme")
    assert model.calls == 1  # all numeric passages fit in one call
    assert grounder.drop_counts() == {"fact_consistency": 2}
    assert sorted(d.reason for d in grounder.drops) == ["quote not found in the passage", "value not in the quote"]
    assert len(out.findings) == 1
    f = out.findings[0]
    assert f.finding_type == "fact_inconsistent" and f.area == "cite"
    assert "₹1,499 on /products/steel" in f.evidence and "₹1,299 on /pricing" in f.evidence
    assert f.url == "https://s.test/products/steel"  # product page read first


def test_fact_batches_read_product_pages_first_and_only_passages_with_numbers():
    pages = _pages()
    index = PassageIndex(build_passages(pages))
    calls = fact_consistency.batches(pages, index, words_per_call=10, max_calls=5)
    order = [p.page_index for batch in calls for p in batch]
    assert order[:2] == [1, 2] and 3 not in order  # about page has no number
    assert len(fact_consistency.batches(pages, index, words_per_call=1, max_calls=2)) == 2


# -- claim support ------------------------------------------------------------------------

def _claim_pages():
    return [
        page(0, "https://s.test/", "<h1>Acme</h1><p>India's No. 1 kettle brand. Our kettles boil 2x faster than "
             "ordinary kettles. Every kettle is BPA free and certified food safe.</p>", "home"),
        page(1, "https://s.test/about", "<p>Certified food safe by the Bureau of Indian Standards, licence CM/L-1234.</p>", "about"),
    ]


class ClaimModel:
    def __call__(self, messages, name, schema, strict):
        shown = _ids(messages[-1]["content"])
        home = next(i for i, t in shown.items() if "No. 1" in t) if name == "Claims" else None
        if name == "Claims":
            claims = [
                dict(claim="No. 1 brand", kind="superlative", quote="India's No. 1 kettle brand", passage_id=home),
                dict(claim="2x faster", kind="statistic", quote="boil 2x faster than ordinary kettles", passage_id=home),
                dict(claim="food safe", kind="certification", quote="certified food safe", passage_id=home),
                dict(claim="eco", kind="environmental", quote="100% plastic free packaging", passage_id=home),  # invented
            ]
            return json.dumps({"claims": claims}), 300
        user = messages[-1]["content"]
        about = next((i for i, t in shown.items() if "Bureau" in t), "")
        results = []
        for cid in re.findall(r"^- (c\d+):", user, re.M):
            r = dict(claim_id=cid, supported=False, evidence="", quote="", passage_id="")
            if cid == "c3":
                r.update(supported=True, evidence="BIS licence", quote="Bureau of Indian Standards, licence CM/L-1234",
                         passage_id=about)
            if cid == "c2":  # claims support, but the quote is invented: dropped, no finding
                r.update(supported=True, evidence="lab test", quote="tested by an independent lab", passage_id=about or "p-0-1")
            results.append(r)
        return json.dumps({"results": results}), 300


def test_claim_support(tmp_path):
    pages = _claim_pages()
    passages = build_passages(pages)
    index, grounder = PassageIndex(passages), Grounder.of(passages)
    out = claim_support.run(pages, index, make_llm(ClaimModel(), tmp_path), grounder)
    assert [f.observed["claim"] for f in out.findings] == ["No. 1 brand"]
    f = out.findings[0]
    assert f.finding_type == "claim_unsupported" and "India's No. 1 kettle brand" in f.evidence
    statuses = {r.get("claim", r.get("claim_id")): r["status"] for r in out.results}
    assert statuses["eco"].startswith("dropped claim")
    assert statuses["food safe"] == "supported"
    assert statuses["2x faster"] == "dropped: quote not found in the passage"
    assert grounder.drop_counts() == {"claim_support": 2}
    assert out.prompt_version == "claim_extraction/1+claim_support/1"


# -- the stage ----------------------------------------------------------------------------

def test_stage_runs_named_tasks_only_and_uses_saved_brand_context(tmp_path):
    seen = []

    def transport(messages, name, schema, strict):
        seen.append(name)
        if name == "Facts":
            return json.dumps({"facts": []}), 10
        return json.dumps({"answers": []}), 10

    log = RunLog(site="s", start_url="https://s.test/", mode="demo", max_pages=10, started_at=NOW)
    result = run_ai_stage(_pages(), log, make_llm(transport, tmp_path), tasks=["fact_consistency"],
                          brand_context=("products", "Acme"))
    assert set(seen) == {"Facts"} and [o.task for o in result.outputs] == ["fact_consistency"]
    with pytest.raises(KeyError):
        run_ai_stage(_pages(), log, make_llm(transport, tmp_path), tasks=["nope"])
    assert TASKS == ("brand_clarity", "buyer_questions", "fact_consistency", "claim_support")


# -- evals --------------------------------------------------------------------------------

@pytest.fixture
def labels_dir(tmp_path, monkeypatch):
    from evals import export

    monkeypatch.setattr(export, "LABELS_DIR", tmp_path / "labels")
    return tmp_path / "labels"


def _saved_run(root, site, results_by_task):
    run = root / site / "2026-12-09T100000"
    run.mkdir(parents=True)
    passages = [{"id": "p-0-1", "url": f"https://{site}/", "page_index": 0, "text": "Returns within 30 days."}]
    (run / "passages.json").write_text(json.dumps(passages), encoding="utf-8")
    tasks = [{"task": t, "prompt_version": f"{t}/1", "error": None, "replies": [], "results": r, "findings": []}
             for t, r in results_by_task.items()]
    (run / "ai_outputs.json").write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
    return run


def _bq(qid, status):
    return {"question_id": qid, "question": f"{qid}?", "passages": ["p-0-1"], "status": status,
            "answer": "30 days", "quote": "Returns within 30 days", "passage_id": "p-0-1"}


def test_export_label_and_agreement(tmp_path, labels_dir, monkeypatch):
    from evals import agreement, export, label

    runs = tmp_path / "runs"
    for site in ("a.test", "b.test"):
        _saved_run(runs, site, {"buyer_questions": [_bq("returns", "grounded"), _bq("price", "not answered"),
                                                    _bq("bad", "dropped: no such passage")]})
    counts = export.export(runs, per_task=3)
    assert counts["buyer_questions"] == 3  # dropped items are not exported; round robin over sites
    items = export.load("buyer_questions")
    assert [i["site"] for i in items] == ["a.test", "b.test", "a.test"]
    assert items[0]["passages"][0]["text"] == "Returns within 30 days." and items[0]["model"]["verdict"] == "answered"

    answers = iter(["c", "x", "i the price is on p-0-1", "q"])
    printed = []
    assert label.label_task("buyer_questions", ask=lambda _: next(answers), out=printed.append) is False
    labelled = export.load("buyer_questions")
    assert [i["label"] for i in labelled] == ["correct", "incorrect", ""]
    assert labelled[1]["note"] == "the price is on p-0-1"

    # Exporting again keeps the labels.
    export.export(runs, per_task=3)
    assert [i["label"] for i in export.load("buyer_questions")][:2] == ["correct", "incorrect"]

    monkeypatch.setattr(agreement, "OUT", tmp_path / "agreement.json")
    data = agreement.compute()
    assert data["tasks"]["buyer_questions"] == {"items": 3, "labelled": 2, "correct": 1, "rate": 0.5,
                                                "prompt_versions": ["buyer_questions/1"]}
    assert data["tasks"]["claim_support"]["rate"] is None


def test_export_always_shows_the_evidence(tmp_path, labels_dir):
    from evals import export

    run = _saved_run(tmp_path / "runs", "a.test", {
        "buyer_questions": [dict(_bq("price", "grounded"), passages=["p-0-2"])],
        "brand_clarity": [{"part": "what", "status": "grounded", "stated": True, "answer": "x", "quote": "y",
                           "passage_id": "p-0-1"}]})  # an older run: shown passages not recorded
    (run / "passages.json").write_text(json.dumps(
        [{"id": i, "url": "https://a.test/", "page_index": 0, "text": i} for i in ("p-0-1", "p-0-2")]), encoding="utf-8")
    items = export.items_for(run)
    assert [p["id"] for p in items["buyer_questions"][0]["passages"]] == ["p-0-1", "p-0-2"]  # quoted one added
    assert items["brand_clarity"] == []


# -- buyer questions: answers likely on a page that was not crawled -------------------------

from auditor.ai.tasks import buyer_questions as bq  # noqa: E402


def _q(qid):
    return next(q for qs in bq.QUESTIONS.values() for q in qs if q.id == qid)


@pytest.mark.parametrize("qid,url", [
    ("returns", "https://s.test/pages/returns-exchanges"),
    ("delivery_area", "https://s.test/en/legal-pages/shipping-and-returns-policy.html"),
    ("shipping_cost", "https://s.test/policies/shipping-policy"),
    ("cancel", "https://s.test/terms"),
    ("integrations", "https://s.test/integrations"),
    ("usage", "https://s.test/pages/shoe-care"),
    ("payment", "https://s.test/help/faq"),  # help pages count for practical questions
])
def test_likely_page_is_found(qid, url):
    assert bq.likely_pages(_q(qid), [url]) == [url]


@pytest.mark.parametrize("qid,url", [
    ("returns", "https://s.test/blogs/baby-care/return-to-work-after-maternity-leave"),  # article
    ("price", "https://s.test/business/2026/dec/08/canned-cocktails-prices"),  # dated article
    ("delivery_area", "https://s.test/pages/best-shoes-for-nurses-to-support-you-through-the-day"),  # long slug
    ("payment", "https://s.test/collections/pay-it-to-the-planet"),  # catalogue page
    ("returns", "https://s.test/products/free-returns-coverage"),
    ("usage", "https://s.test/pages/careers-retail"),  # "careers" is not "care"
    ("difference", "https://s.test/help"),  # help pages do not say how a product differs
    ("audience", "https://s.test/pages/returns"),  # question with no page words
])
def test_unrelated_pages_are_not_named(qid, url):
    assert bq.likely_pages(_q(qid), [url]) == []


def test_topic_pages_rank_before_help_pages_and_crawled_pages_are_excluded():
    pages = [page(0, "https://s.test/", "<a href='/help'>Help</a><a href='/shipping'>Shipping</a>"
                  "<a href='https://other.test/shipping'>x</a><a href='/returns'>Returns</a>", "home"),
             page(1, "https://s.test/returns", "<p>Return within 30 days.</p>")]
    unread = bq.unread_pages(pages, ["https://s.test/policies/shipping-policy"])
    assert "https://s.test/returns" not in unread and not any("other.test" in u for u in unread)
    assert bq.likely_pages(_q("delivery_area"), unread) == [
        "https://s.test/shipping", "https://s.test/policies/shipping-policy", "https://s.test/help"]


def test_unanswered_question_with_an_uncrawled_policy_page_is_unverified(tmp_path):
    pages = [page(0, "https://s.test/", "<h1>Acme</h1><p>Electric kettles for home kitchens.</p>"
                  "<a href='/pages/shipping-policy'>Shipping</a>", "home")]
    passages = build_passages(pages)

    def transport(messages, name, schema, strict):
        qids = re.findall(r"^- (\w+): ", messages[-1]["content"], re.M)
        return json.dumps({"answers": [dict(question_id=q, answered=False, answer="", quote="", passage_id="")
                                       for q in qids]}), 10

    out = bq.run(pages, PassageIndex(passages), make_llm(transport, tmp_path), Grounder.of(passages), "products")
    by_q = {f.observed["question_id"]: f for f in out.findings}
    delivery = by_q["delivery_area"]
    assert delivery.severity == 1 and delivery.heuristic and delivery.observed["verified"] is False
    assert delivery.observed["likely_on_uncrawled_pages"] == ["https://s.test/pages/shipping-policy"]
    assert delivery.evidence.startswith("Unverified:") and "/pages/shipping-policy" in delivery.evidence
    price = by_q["price"]  # no likely page: a normal finding
    assert price.severity == 2 and not price.heuristic and price.observed["verified"] is True
