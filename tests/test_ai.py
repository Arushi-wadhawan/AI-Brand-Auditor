"""Day 4: passages, BM25, the LLM client, quote verification, and the first two AI tasks.

No test reaches the Groq API: the LLM gets a fake transport, and conftest removes the key.
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel

from auditor import config, pipeline
from auditor.ai import llm as llm_mod
from auditor.ai.grounding import Grounder, normalise
from auditor.ai.llm import LLM, LLMError, LLMQuotaError, LLMUnavailable, RateLimited, check_host, strict_schema
from auditor.ai.passages import PassageIndex, block_lines, build_passages, chunk
from auditor.ai.stage import run_ai_stage
from auditor.ai.tasks import brand_clarity, buyer_questions
from auditor.ai.tasks.common import load_prompt
from auditor.browser import LockedBrowser
from auditor.models import Page, Passage, RunLog

NOW = "2026-12-09T10:00:00+00:00"


def page(index: int, url: str, body: str, page_type: str = "other") -> Page:
    html = f"<html><head><title>t</title></head><body>{body}</body></html>"
    return Page(index=index, url=url, final_url=url, status=200, page_type=page_type, fetched_at=NOW,
                raw_html=html, rendered_html=html, raw_text="x", rendered_text="x")


def words(n: int, word: str = "kettle") -> str:
    return " ".join(f"{word}{i}" for i in range(n))


# -- passages -----------------------------------------------------------------------------

def test_block_lines_keep_blocks_apart_and_inline_words_separate():
    lines = block_lines(
        "<body><h2>Returns</h2><p>Return within <b>30</b> days.</p>"
        "<div><span>Shop</span><span>Men</span></div><ul><li>One</li><li>Two</li></ul></body>")
    assert lines == [("Returns", True), ("Return within 30 days.", False), ("Shop Men", False),
                     ("One", False), ("Two", False)]


def test_menus_banners_code_and_hidden_parts_are_left_out():
    lines = block_lines(
        "<body><nav><a>Home</a></nav><div id='cookie-banner'>We use cookies</div>"
        "<div class='consent-modal'>Accept all</div><div role='dialog'>Sign up now</div>"
        "<p hidden>secret</p><pre>import os</pre><p>Real text.</p></body>")
    assert [t for t, _ in lines] == ["Real text."]


def test_chunk_sizes_follow_the_limits():
    lines = [(words(40, f"w{i}x"), False) for i in range(10)]  # 400 words in 40-word blocks
    out = chunk(lines, 80, 150)
    sizes = [len(p.split()) for p in out]
    # A short last block joins the passage before it, which may then go up to 1.3 x the limit.
    assert all(80 <= s <= 195 for s in sizes) and sizes[:-1] == [120, 120], sizes
    assert sum(sizes) == 400


def test_heading_starts_a_new_passage_once_the_current_one_is_long_enough():
    out = chunk([(words(90), False), ("Delivery", True), (words(20, "d"), False)], 80, 150)
    assert out[0].split()[-1] == "kettle89" and out[1].startswith("Delivery")


def test_long_line_is_cut_at_sentences():
    long_line = " ".join(f"Sentence {i} has a few words here." for i in range(40))  # 280 words
    out = chunk([(long_line, False)], 80, 150)
    assert all(len(p.split()) <= 195 for p in out) and len(out) >= 2
    assert out[0].endswith(".")


def test_passages_are_numbered_per_page_and_boilerplate_is_kept_once():
    footer = "<footer><p>Acme Kettles, 12 MG Road. Free delivery on all orders.</p></footer>"
    pages = [page(i, f"https://s.test/p{i}", f"<p>{words(30, f'p{i}w')}</p>{footer}") for i in range(4)]
    passages = build_passages(pages)
    assert [p.id for p in passages] == ["p-0-1", "p-1-1", "p-2-1", "p-3-1"]
    assert sum("Free delivery" in p.text for p in passages) == 1
    assert "Free delivery" in passages[0].text


def test_only_status_200_pages_give_passages():
    broken = page(1, "https://s.test/gone", "<p>Not found page text.</p>")
    broken.status = 404
    assert [p.page_index for p in build_passages([page(0, "https://s.test/", "<p>Hello there.</p>"), broken])] == [0]


def test_bm25_finds_the_passage_that_answers():
    passages = [
        Passage(id="p-0-1", url="u", page_index=0, text="Our kettles boil water in three minutes."),
        Passage(id="p-1-1", url="u", page_index=1, text="Returns: you can return any kettle within 30 days for a full refund."),
        Passage(id="p-2-1", url="u", page_index=2, text="We deliver across the country in five days."),
    ]
    q = buyer_questions.QUESTIONS["products"][6]  # returns
    hits = buyer_questions.candidates(q, PassageIndex(passages))
    assert hits[0].id == "p-1-1"
    assert PassageIndex(passages).search("zebra giraffe") == []
    assert PassageIndex([]).search("anything") == []


# -- grounding ----------------------------------------------------------------------------

PASSAGES = [
    Passage(id="p-0-1", url="https://s.test/", page_index=0,
            text="We make electric kettles for home kitchens. Delivery takes 3–5 days across the country."),
    Passage(id="p-1-1", url="https://s.test/faq", page_index=1,
            text="“Two years” warranty from the date of purchase. Price: Rs499 only."),
]


def test_verbatim_quote_passes_after_normalising_quotes_dashes_case_and_spaces():
    g = Grounder.of(PASSAGES)
    assert g.verify("t", "delivery takes 3-5  days", "p-0-1")
    assert g.verify("t", '"Two years" warranty from the date', "p-1-1")
    assert g.verify("t", "…Price: Rs 499 only…", "p-1-1")  # wrapper ellipses, split word
    assert g.drop_counts() == {} and g.checked["t"] == 3


def test_fabricated_quote_is_dropped_and_counted():
    g = Grounder.of(PASSAGES)
    assert not g.verify("brand_clarity", "kettles for professional chefs", "p-0-1")
    assert not g.verify("brand_clarity", "We make kettles for home kitchens", "p-0-1")  # paraphrase
    assert g.drop_counts() == {"brand_clarity": 2}
    assert g.drops[0].reason == "quote not found in the passage"


def test_wrong_or_unshown_passage_id_is_dropped():
    g = Grounder.of(PASSAGES)
    assert not g.verify("t", "We make electric kettles", "p-1-1")  # real text, wrong passage
    assert not g.verify("t", "We make electric kettles", "p-9-9")
    assert not g.verify("t", "We make electric kettles", "p-0-1", shown={"p-1-1"})
    assert [d.reason for d in g.drops] == [
        "quote not found in the passage", "no such passage", "passage was not given to the model"]


def test_too_short_quote_is_dropped():
    g = Grounder.of(PASSAGES)
    assert not g.verify("t", "We", "p-0-1")
    assert g.drops[0].reason == "quote too short to verify"


def test_hyphen_look_alikes_match_a_plain_hyphen():
    g = Grounder.of([Passage(id="p-0-1", url="u", page_index=0, text="An instant best-seller, third-party verified.")])
    assert g.verify("t", "an instant best‑seller, third‐party verified", "p-0-1")


def test_findings_quote_the_page_not_the_model():
    g = Grounder.of([Passage(id="p-0-1", url="u", page_index=0, text="It is an  instant best-seller, sold widely.")])
    assert g.page_text("an instant best‑seller", "p-0-1") == "an  instant best-seller"
    assert g.page_text("not there at all", "p-0-1") == "not there at all"


def test_normalise():
    assert normalise("‘A’  — B…") == "'a' - b..."


# -- the LLM client -----------------------------------------------------------------------

class Reply(BaseModel):
    answer: str


class FakeTransport:
    def __init__(self, *replies, tokens: int = 100):
        self.replies = list(replies)
        self.tokens = tokens
        self.calls: list[list[dict]] = []

    def __call__(self, messages, schema_name, schema, strict):
        self.calls.append(messages)
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r, self.tokens


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def make_llm(transport, tmp_path, **kw) -> LLM:
    clock = FakeClock()
    return LLM(model="openai/gpt-oss-120b", api_key="test", cache_dir=tmp_path / "cache",
               transport=transport, clock=clock, sleep=clock.sleep, **kw)


def ask(llm, user="hello", version="t/1"):
    return llm.complete(task="t", prompt_version=version, system="sys", user=user, output=Reply)


def test_cache_hit_makes_no_api_call(tmp_path):
    t = FakeTransport('{"answer": "yes"}')
    first = make_llm(t, tmp_path)
    assert ask(first).answer == "yes"
    second = make_llm(t, tmp_path)  # a new run, same cache folder
    assert ask(second).answer == "yes"
    assert len(t.calls) == 1
    assert (second.calls, second.cache_hits) == (0, 1)


def test_new_prompt_version_or_input_misses_the_cache(tmp_path):
    t = FakeTransport('{"answer": "yes"}')
    llm = make_llm(t, tmp_path)
    ask(llm)
    ask(llm, version="t/2")
    ask(llm, user="other page")
    assert len(t.calls) == 3


def test_offline_mode_with_no_cache_entry_raises(tmp_path):
    with pytest.raises(LLMUnavailable):
        ask(make_llm(FakeTransport('{"answer": "x"}'), tmp_path, offline=True))


def test_missing_key_raises_unavailable(tmp_path):
    with pytest.raises(LLMUnavailable, match="GROQ_API_KEY"):
        ask(LLM(api_key="", cache_dir=tmp_path))


def test_invalid_json_gets_one_retry(tmp_path):
    t = FakeTransport("not json", '{"answer": "fixed"}')
    llm = make_llm(t, tmp_path)
    assert ask(llm).answer == "fixed"
    assert len(t.calls) == 2 and "not valid JSON" in t.calls[1][-1]["content"]


def test_invalid_json_twice_is_an_error(tmp_path):
    with pytest.raises(LLMError, match="schema twice"):
        ask(make_llm(FakeTransport('{"wrong": 1}'), tmp_path))


def test_rate_limit_waits_for_retry_after_then_succeeds(tmp_path):
    t = FakeTransport(RateLimited(7.0, "rate limit: tokens per minute"), '{"answer": "ok"}')
    llm = make_llm(t, tmp_path)
    assert ask(llm).answer == "ok"
    assert 7.0 in llm._sleep.__self__.slept and llm.calls == 2


def test_rate_limit_gives_up_after_two_retries(tmp_path):
    llm = make_llm(FakeTransport(RateLimited(1.0, "tokens per minute")), tmp_path)
    with pytest.raises(LLMQuotaError, match="after 2 retries"):
        ask(llm)
    assert llm.calls == 3


@pytest.mark.parametrize("err", [RateLimited(1.0, "Limit reached: tokens per day (TPD)"), RateLimited(3600.0, "x")])
def test_daily_quota_fails_at_once(tmp_path, err):
    llm = make_llm(FakeTransport(err), tmp_path)
    with pytest.raises(LLMQuotaError, match="quota"):
        ask(llm)
    assert llm.calls == 1


def test_throttle_spaces_calls_by_tokens_per_minute(tmp_path):
    t = FakeTransport('{"answer": "ok"}', tokens=600)
    llm = make_llm(t, tmp_path, tokens_per_min=1000)
    for i in range(3):  # each call uses 600 tokens and the next is estimated at ~800: one per minute
        ask(llm, user=f"page {i}")
    slept = llm._sleep.__self__.slept
    assert len(slept) == 2 and all(s > 55 for s in slept)


def test_host_lock():
    assert check_host("https://api.groq.com") == "https://api.groq.com"
    for bad in ("https://api.groq.com.evil.test", "https://example.com/openai/v1", "http://localhost:8000"):
        with pytest.raises(LLMError, match="refusing"):
            check_host(bad)


def test_groq_base_url_from_environment_is_refused(monkeypatch):
    monkeypatch.setenv("GROQ_BASE_URL", "https://proxy.example.com")
    with pytest.raises(LLMError, match="refusing"):
        llm_mod.GroqTransport("key", "openai/gpt-oss-120b")


def test_real_transport_is_built_for_groq_only(monkeypatch):
    t = llm_mod.GroqTransport("key", "openai/gpt-oss-120b")  # builds the client; sends nothing
    assert t.client.base_url.host == "api.groq.com"
    assert t.client.max_retries == 0


def test_strict_schema_makes_every_property_required():
    schema = strict_schema(brand_clarity.BrandClarity)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    what = schema["properties"]["what"]
    assert what["additionalProperties"] is False and set(what["required"]) == {"stated", "answer", "quote", "passage_id"}
    assert "$ref" not in json.dumps(schema)


def test_prompts_are_versioned():
    for task in ("brand_clarity", "buyer_questions"):
        version, text = load_prompt(task)
        assert version.startswith(f"{task}/") and len(text) > 200


def test_every_business_kind_has_twelve_distinct_questions():
    for kind, qs in buyer_questions.QUESTIONS.items():
        assert len(qs) == 12 and len({q.id for q in qs}) == 12, kind


# -- the AI stage on the fixture site, with a scripted model --------------------------------

_BLOCK = re.compile(r"\[(p-\d+-\d+)\] \(([^)]*)\)\n(.*)")


class ScriptedModel:
    """Answers like a model would, from the passages it is shown, with planted mistakes:

    brand clarity: 'what' quoted correctly, 'who_for' with an invented quote, 'where' not stated.
    buyer questions: warranty answered correctly, price answered with a wrong passage ID,
    everything else not answered.
    """

    def __init__(self):
        self.calls = 0

    def __call__(self, messages, schema_name, schema, strict):
        self.calls += 1
        user = messages[-1]["content"]
        shown = {m.group(1): m.group(3) for m in _BLOCK.finditer(user)}
        if schema_name == "BrandClarity":
            pid = next(i for i, t in shown.items() if "Electric kettles" in t)
            no = {"stated": False, "answer": "", "quote": "", "passage_id": ""}
            reply = {
                "brand_name": "Acme Kettles", "business_kind": "products",
                "what": {"stated": True, "answer": "Electric kettles.", "quote": "Electric kettles for home kitchens", "passage_id": pid},
                "who_for": {"stated": True, "answer": "Chefs.", "quote": "built for professional chefs", "passage_id": pid},
                "where": no,
                "draft_summary": "Acme Kettles makes electric kettles for home kitchens.",
            }
            return json.dumps(reply), 500
        if schema_name == "Drafts":  # handoff drafts for the unanswered questions
            ids = re.findall(r"^- (\w+): ", user, re.M)
            drafts = [{"question_id": q, "answer": "We [answer for " + q + "].", "missing_facts": [q]} for q in ids]
            return json.dumps({"drafts": drafts}), 300
        answers = []
        for qid in re.findall(r"^- (\w+): ", user, re.M):
            a = {"question_id": qid, "answered": False, "answer": "", "quote": "", "passage_id": ""}
            pid = next((i for i, t in shown.items() if "Two years" in t), None)
            if qid == "warranty" and pid:
                a.update(answered=True, answer="Two years.", quote="Two years from the date of purchase", passage_id=pid)
            if qid == "price":
                a.update(answered=True, answer="1499", quote="Price: ₹1,499", passage_id="p-99-1")
            answers.append(a)
        return json.dumps({"answers": answers}), 400


@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=300) as b:
        yield b


@pytest.mark.browser
def test_ai_stage_drops_and_counts_ungrounded_answers(site, client, browser, tmp_path):
    model = ScriptedModel()
    llm = make_llm(model, tmp_path)
    first_two = ["brand_clarity", "buyer_questions"]  # Day 5's tasks are tested in test_ai_day5.py
    audit = pipeline.run_audit(site, 20, "full", client, browser, llm=llm, ai_tasks=first_two)
    log = audit.log
    ai = [f for f in audit.findings if f.source == "ai"]

    assert log.grounding_drops == {"brand_clarity": 1, "buyer_questions": 1}
    assert log.grounding_checked == {"brand_clarity": 2, "buyer_questions": 2}
    assert not log.partial_stages

    brand = [f for f in ai if f.check == "brand_clarity"]
    assert len(brand) == 1
    assert brand[0].observed["missing"] == ["where"]  # who_for was dropped, not reported missing
    assert set(brand[0].observed["stated"]) == {"what"} and brand[0].severity == 2
    assert brand[0].finding_type == "brand_unclear" and brand[0].prompt_version == "brand_clarity/1"
    crawled = [p.final_url for p in audit.crawl.pages if p.status == 200]
    assert brand[0].observed["crawled_pages"] == crawled
    assert set(brand[0].observed["pages_read"]) <= set(crawled)
    assert f"of {len(crawled)} crawled pages" in brand[0].evidence and "(p-0-" in brand[0].evidence

    unanswered = {f.observed["question_id"] for f in ai if f.check == "buyer_questions"}
    assert len(unanswered) == 10 and not unanswered & {"warranty", "price"}
    for f in ai:
        if f.check == "buyer_questions":
            assert f"None of the {len(crawled)} crawled pages" in f.evidence
            assert f.observed["crawled_pages"] == crawled
            assert all(re.search(rf"\({pid}[,)]", f.evidence) or pid in f.evidence for pid in f.observed["passages_read"])
    assert all(f.model == "openai/gpt-oss-120b" and f.url == site + "/" for f in ai)

    # IDs are unique across technical and AI findings, numbered per area.
    ids = [f.finding_id for f in audit.findings]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"(access|understand|cite)-\d{3}", i) for i in ids)
    assert log.llm_calls == model.calls == 5  # 1 brand clarity + 3 batches of 4 questions + 1 FAQ drafts call

    run_dir = pipeline.save(audit, tmp_path / "runs")
    outputs = json.loads((run_dir / "ai_outputs.json").read_text(encoding="utf-8"))
    assert [d["reason"] for d in outputs["grounding_drops"]] == ["quote not found in the passage", "no such passage"]
    assert (run_dir / "passages.json").exists()

    # Same site again: every reply comes from the cache, so the AI findings are identical.
    again = make_llm(model, tmp_path)
    log2 = RunLog(site=site, start_url=site, mode="full", max_pages=20, started_at=NOW)
    second = run_ai_stage(audit.crawl.pages, log2, again, tasks=first_two)
    assert again.calls == 0 and again.cache_hits == 5 and model.calls == 5
    assert [f.evidence for f in second.findings] == [f.evidence for f in ai]


def _fixture_pages():
    return [
        page(0, "https://s.test/", "<h1>Acme</h1><p>Electric kettles for home kitchens.</p>", "home"),
        page(1, "https://s.test/faq", "<p>Warranty: two years from the date of purchase.</p>", "faq"),
    ]


def test_quota_error_marks_the_ai_stage_partial_without_failing(tmp_path):
    llm = make_llm(FakeTransport(RateLimited(None, "Rate limit reached: requests per day (RPD)")), tmp_path)
    log = RunLog(site="s", start_url="https://s.test/", mode="demo", max_pages=10, started_at=NOW)
    result = run_ai_stage(_fixture_pages(), log, llm)
    assert result.findings == []
    assert log.partial_stages[0].startswith("ai:brand_clarity: Groq quota used up")
    assert [s.split(":")[1] for s in log.partial_stages] == [
        "brand_clarity", "buyer_questions", "fact_consistency", "claim_support"]
    assert "quota used up" in log.partial_stages[0]
    assert all(s.split(": ", 1)[1].startswith("not run: Groq quota used up") for s in log.partial_stages[1:])
    assert llm.calls == 1  # later tasks did not call again on a spent quota


def test_quota_running_out_mid_task_keeps_earlier_results(tmp_path):
    model = ScriptedModel()
    calls = {"n": 0}

    def transport(messages, name, schema, strict):
        calls["n"] += 1
        if calls["n"] >= 3:  # brand clarity and one batch succeed, then the quota is spent
            raise RateLimited(None, "tokens per day (TPD)")
        user = messages[-1]["content"]
        if name == "BrandClarity":
            pid = re.search(r"\[(p-\d+-\d+)\]", user).group(1)
            no = {"stated": False, "answer": "", "quote": "", "passage_id": ""}
            return json.dumps({"brand_name": "", "business_kind": "products", "what": no, "who_for": no,
                               "where": no, "draft_summary": ""}), 10
        return model(messages, name, schema, strict)

    llm = make_llm(transport, tmp_path)
    log = RunLog(site="s", start_url="https://s.test/", mode="demo", max_pages=10, started_at=NOW)
    pages = _fixture_pages() + [page(2 + i, f"https://s.test/x{i}", f"<p>{q.text} {q.search}</p>")
                                for i, q in enumerate(buyer_questions.QUESTIONS["products"])]
    result = run_ai_stage(pages, log, llm)
    assert any(f.check == "brand_clarity" and f.severity == 3 for f in result.findings)
    assert sum(f.check == "buyer_questions" for f in result.findings) >= 1  # from the first batch
    assert any(s.startswith("ai:buyer_questions: Groq quota used up") for s in log.partial_stages)


def test_no_key_marks_partial_and_makes_no_call(tmp_path):
    log = RunLog(site="s", start_url="https://s.test/", mode="demo", max_pages=10, started_at=NOW)
    result = run_ai_stage(_fixture_pages(), log, LLM(cache_dir=tmp_path))
    assert result.findings == [] and log.llm_calls == 0
    assert "GROQ_API_KEY is not set" in log.partial_stages[0]
