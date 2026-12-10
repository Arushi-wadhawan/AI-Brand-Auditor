"""Day 6: recommendations, HANDOFF.md, --recheck (plan 5.1, 5.2).

Done-when: the report and handoff build from a saved run, every recommendation has one
section with all five parts, every finding is in exactly one section, and every template
has a finding type (and back).
"""

from __future__ import annotations

import json
import re

import pytest

from audit import main as cli
from auditor import handoff, pipeline, recheck, recommend, report, store
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks import faq_drafts
from auditor.browser import LockedBrowser
from auditor.checks.base import assign_ids, new_finding
from auditor.finding_types import FINDING_TYPES
from auditor.models import Page, Passage, RunLog
from tests.conftest import _site_handler

NOW = "2026-12-10T10:00:00+05:30"
S = "https://s.test"


def page(i: int, path: str, ptype: str, html: str = "<h1>Title</h1><p>Text.</p>") -> Page:
    return Page(index=i, url=S + path, final_url=S + path, status=200, page_type=ptype, fetched_at=NOW,
                raw_html=f"<html><head><title>Acme | {path}</title></head><body>{html}</body></html>",
                raw_text="Title Text.")


PAGES = [
    page(0, "/", "home", '<h1>Acme kettles</h1><a href="https://www.instagram.com/acme">ig</a>'),
    page(1, "/products/a", "product", "<h1>Steel kettle</h1>"),
    page(2, "/products/b", "product", "<h1>Glass kettle</h1>"),
    page(3, "/products/c", "product", "<h1>Copper kettle</h1>"),
    page(4, "/about", "about"),
    page(5, "/blog/post", "blog", "<h1>How to descale</h1>"),
    page(6, "/faq", "faq", "<h1>FAQ</h1><h2>Do you ship abroad?</h2>"),
    page(7, "/pricing", "pricing"),
]


def f(check: str, url: str, evidence: str = "evidence", severity: int | None = None, **observed):
    return new_finding(check, S + url, evidence, observed, fetched_at=NOW, severity=severity)


def one_of_each():
    """A finding of each of the 15 types, with the observed fields the real checks write."""
    fs = [
        f("robots_ai_agents", "/robots.txt", "User-agent: GPTBot / Disallow: /", agent="GPTBot", purpose="training",
          rules=["Disallow: /"], rule_line=6, blocked_urls=[S + "/", S + "/about"]),
        f("robots_ai_agents", "/robots.txt", "User-agent: PerplexityBot / Disallow: /", severity=3,
          agent="PerplexityBot", purpose="search", rules=["Disallow: /"], blocked_urls=[S + "/"]),
        f("fetch_as_agent", "/", "As ClaudeBot: HTTP 403; our crawler got HTTP 200 with page text",
          agent="ClaudeBot", purpose="training", pages=[{"url": S + "/", "status": 403}]),
        f("js_dependency", "/about", 'Only 5% of the rendered text is in the raw HTML. Missing without JavaScript: "Our story began"',
          coverage=0.05),
        f("robots_meta", "/faq", "noindex", directives=[{"source": "meta", "agent": "robots", "directive": "noindex",
                                                          "raw": '<meta name="robots" content="noindex">'}],
          page_type="faq"),
        f("sitemap", "/sitemap.xml", "2 pages missing", problem="key_pages_missing",
          missing=[S + "/about", S + "/faq"]),
        f("jsonld", "/", "no Organization JSON-LD", page_type="home", required_type="Organization"),
        f("jsonld", "/products/a", "no Product JSON-LD", page_type="product", required_type="Product"),
        f("jsonld", "/products/b", "no Product JSON-LD", page_type="product", required_type="Product"),
        f("jsonld", "/blog/post", "Article missing author", page_type="blog", required_type="Article",
          missing_properties=["author"]),
        f("jsonld", "/faq", "no FAQPage JSON-LD", page_type="faq", required_type="FAQPage"),
        f("meta_headings", "/about", "no meta description", page_type="about", issues=["no meta description"]),
        f("meta_headings", "/products/c", "two H1s", page_type="product", issues=["2 different H1s"]),
        f("facts_in_text", "/products/c", "price only in JSON-LD", page_type="product",
          price_found_in="json-ld", price_value="₹1,499"),
        f("canonical", "/pricing", "canonical points to home", issues=["points to home"], page_type="pricing"),
        f("author_date", "/blog/post", "no date", missing=["a date"], page_type="blog"),
        f("entity_details", "/", "no address", missing=["address", "sameAs"],
          social_links_on_home=["https://www.instagram.com/acme"]),
    ]
    ai = [
        f("brand_clarity", "/", "does not state where", missing=["where"],
          stated={"what": {"quote": "Electric kettles", "url": S + "/", "passage_id": "p-0-1"}},
          draft_summary="Acme makes electric kettles.", pages_read=[S + "/"], passages_read=["p-0-1"]),
        f("buyer_questions", "/", "unanswered", question_id="returns", question="What is the return policy?",
          verified=True, likely_on_uncrawled_pages=[], passages_read=["p-0-1"], pages_read=[S + "/"]),
        f("buyer_questions", "/", "unverified", severity=1, question_id="delivery_area",
          question="Where do you deliver?", verified=False,
          likely_on_uncrawled_pages=[S + "/pages/shipping"], passages_read=[], pages_read=[]),
        f("fact_consistency", "/products/a", "price differs", entity="steel kettle", attribute="price",
          values=[{"value": "499", "unit": "INR", "quote": "₹499", "url": S + "/products/a", "passage_id": "p-1-1"},
                  {"value": "549", "unit": "INR", "quote": "₹549", "url": S + "/pricing", "passage_id": "p-7-1"}]),
        f("claim_support", "/about", "unsupported", claim="Best kettle", kind="superlative",
          quote="the best kettle in India", passages_read=["p-4-1"]),
    ]
    for x in ai:
        x.model, x.prompt_version = "openai/gpt-oss-120b", "t/1"
    ai[2].heuristic = True
    return assign_ids(fs + ai)


# --- templates --------------------------------------------------------------------------------

def test_every_finding_type_has_exactly_one_template_and_back():
    assert handoff.template_types() == set(FINDING_TYPES)
    for t in FINDING_TYPES:
        confirm, fix = handoff.load_template(t)
        assert confirm and fix


# --- recommendations ----------------------------------------------------------------------------

def test_every_finding_is_in_exactly_one_recommendation_with_the_spec_priority():
    fs = one_of_each()
    recs = recommend.build(fs, PAGES)
    covered = [i for r in recs for i in r.finding_ids]
    assert sorted(covered) == sorted(x.finding_id for x in fs)
    assert all(x.recommendation_id for x in fs)
    for r in recs:
        assert r.finding_ids and r.priority == round(r.severity * r.reach / r.effort, 2)
        group = [x for x in fs if x.finding_id in r.finding_ids]
        assert r.severity == max(x.severity for x in group)
        assert all(x.evidence for x in group)  # never a recommendation without evidence behind it
    order = [(-r.priority, -r.severity, -len(r.finding_ids)) for r in recs]
    assert order == sorted(order)
    assert [r.id for r in recs] == [f"rec-{n:02d}" for n in range(1, len(recs) + 1)]


def test_grouping_keys():
    fs = one_of_each()
    recs = {r.title: r for r in recommend.build(fs, PAGES)}
    by_type: dict[str, list] = {}
    for r in recs.values():
        by_type.setdefault(r.finding_type, []).append(r)
    # JSON-LD splits by page type: home, product (2 findings, one repair), blog, faq.
    jl = sorted(len(r.finding_ids) for r in by_type["structured_data_missing"])
    assert jl == [1, 1, 1, 2]
    # Answer agents and training agents are separate decisions.
    assert len(by_type["ai_crawler_blocked"]) == 2
    # Verified and unverified buyer questions are separate jobs.
    assert len(by_type["buyer_question_unanswered"]) == 2
    # Titles and headings: the same fix everywhere, so one recommendation.
    assert len(by_type["meta_heading_issue"]) == 1 and len(by_type["meta_heading_issue"][0].finding_ids) == 2


def test_reach_rules():
    fs = one_of_each()
    recs = recommend.build(fs, PAGES)
    by_ft = lambda t, k=0: [r for r in recs if r.finding_type == t][k]  # noqa: E731
    assert by_ft("ai_crawler_blocked").reach == 3  # site-wide type
    assert by_ft("bot_challenge").reach == 3  # on the home page
    assert by_ft("brand_unclear").reach == 3
    product_jsonld = next(r for r in recs if r.finding_type == "structured_data_missing" and len(r.finding_ids) == 2)
    assert product_jsonld.reach == 2  # two pages of a key page type
    assert next(r for r in recs if r.finding_type == "canonical_issue").reach == 1  # one page

    # Covering half the crawled pages counts as site-wide.
    many = assign_ids([f("canonical", p.final_url.removeprefix(S), "x") for p in PAGES[:4]])
    assert recommend.build(many, PAGES)[0].reach == 3


def test_ties_break_on_severity_then_finding_count():
    fs = assign_ids([
        f("meta_headings", "/about", "a", issues=["a"]),  # sev 1, effort 2, reach 1 -> 0.5
        f("author_date", "/blog/post", "b", missing=["a date"]),  # sev 1, effort 2, reach 1 -> 0.5
        f("claim_support", "/about", "c", severity=1, quote="q one", kind="statistic"),
        f("claim_support", "/about", "d", severity=1, quote="q two", kind="statistic"),
    ])
    recs = recommend.build(fs, PAGES)
    assert {r.priority for r in recs} == {0.5}
    assert recs[0].finding_type == "claim_unsupported"  # two findings beat one


# --- handoff -----------------------------------------------------------------------------------

def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^## (rec-\d+) · ", text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def check_handoff(text: str, recs, findings) -> None:
    sections = _sections(text)
    assert list(sections) == [r.id for r in recs]  # one section per recommendation, in priority order
    seen: list[str] = []
    for rec in recs:
        body = sections[rec.id]
        positions = [body.find(f"### {p}") for p in handoff.PARTS]
        assert all(p >= 0 for p in positions) and positions == sorted(positions), rec.id
        listed = re.search(r"findings: (.+?)\s{2}$", body, re.M).group(1).split(", ")
        assert listed == rec.finding_ids
        seen += listed
        assert f"--recheck {rec.id}" in body
        assert not re.search(r"\$[a-z_]+\b", body.replace("$$", "")), f"unfilled template variable in {rec.id}"
    assert sorted(seen) == sorted(x.finding_id for x in findings)  # every finding in exactly one section
    assert text.startswith("# HANDOFF") and "For an AI coding tool" in text


def test_handoff_has_one_complete_section_per_recommendation():
    fs = one_of_each()
    recs = recommend.build(fs, PAGES)
    robots = "User-agent: *\nDisallow: /cart\n\nUser-agent: GPTBot\nDisallow: /\nDisallow: /checkout\n"
    log = RunLog(site=S, start_url=S + "/", mode="demo", max_pages=10, started_at=NOW,
                 robots={"text": robots, "status": 200, "url": S + "/robots.txt"})
    ai_outputs = {"tasks": [{"task": "faq_drafts", "results": [
        {"question_id": "returns", "answer": "You can return items within [return window] of delivery.",
         "missing_facts": ["return window"], "unsupported_numbers": []}]}]}
    text = handoff.render(recs, fs, PAGES, log, ai_outputs)
    check_handoff(text, recs, fs)

    # Paste-ready parts come from the evidence: robots.txt keeps the private Disallow, drops the block.
    gpt = _sections(text)[next(r.id for r in recs if "training" in r.title)]
    assert "User-agent: GPTBot\nAllow: /\nDisallow: /checkout" in gpt
    jl = _sections(text)[next(r.id for r in recs if "Product JSON-LD" in r.title)]
    assert '"@type": "Product"' in jl and '"name": "Steel kettle"' in jl
    buyer = _sections(text)[next(r.id for r in recs if r.title.startswith("Answer"))]
    assert "Draft: check the facts before publishing" in buyer and "[return window]" in buyer
    assert '"@type": "FAQPage"' in buyer
    brand = _sections(text)[next(r.id for r in recs if r.finding_type == "brand_unclear")]
    assert "Draft: check the facts before publishing" in brand and "Acme makes electric kettles." in brand
    unverified = _sections(text)[next(r.id for r in recs if r.title.startswith("Check whether"))]
    assert S + "/pages/shipping" in unverified and "Draft" not in unverified


def test_faq_draft_figures_not_in_the_passages_are_flagged():
    shown = [Passage(id="p-0-1", url=S + "/", page_index=0, text="Free shipping on orders over ₹999.")]
    assert faq_drafts.unsupported_numbers("Free shipping over ₹999, delivered in 5 days.", shown) == ["5"]
    assert faq_drafts.unsupported_numbers("We ship within [delivery time].", shown) == []


def test_faq_drafts_skip_unverified_questions_and_record_figures(tmp_path):
    from tests.test_ai import FakeTransport, make_llm

    fs = one_of_each()
    index = PassageIndex([Passage(id="p-0-1", url=S + "/", page_index=0, text="Electric kettles. Returns accepted.")])
    reply = json.dumps({"drafts": [{"question_id": "returns", "answer": "Return within 30 days.",
                                    "missing_facts": []}]})
    transport = FakeTransport(reply)
    out = faq_drafts.run(fs, index, make_llm(transport, tmp_path), "Acme", "products")
    assert [r["question_id"] for r in out.results] == ["returns"]  # the unverified question is not drafted
    assert out.results[0]["unsupported_numbers"] == ["30"]
    assert "delivery_area" not in transport.calls[0][-1]["content"]


# --- saved run -> report, CLI, recheck -------------------------------------------------------------

@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=300) as b:
        yield b


@pytest.fixture
def switchable_site(httpserver):
    """The fixture site that can be 'fixed' mid-test: serves the faulty pages, then the clean ones."""
    base = httpserver.url_for("/").rstrip("/")
    handlers = {False: _site_handler(base, clean=False), True: _site_handler(base, clean=True)}
    state = {"fixed": False}
    httpserver.expect_request(re.compile(r"^/.*")).respond_with_handler(lambda req: handlers[state["fixed"]](req))
    return base, state


@pytest.mark.browser
def test_report_and_handoff_build_from_a_saved_run_and_recheck_finds_fixes(switchable_site, client, browser,
                                                                           tmp_path, capsys):
    site, state = switchable_site
    audit = pipeline.run_audit(site, 20, "full", client, browser)
    run_dir = pipeline.save(audit, tmp_path / "runs")
    recs = report.build(run_dir)

    findings = store.load_findings(run_dir)
    assert recs and store.load_recommendations(run_dir) == recs
    assert all(x.recommendation_id for x in findings)
    check_handoff((run_dir / "HANDOFF.md").read_text(encoding="utf-8"), recs, findings)

    # The CLI rebuilds the same report offline.
    assert cli([site, "--handoff", "--runs-dir", str(tmp_path / "runs")]) == 0
    assert store.load_recommendations(run_dir) == recs

    robots_rec = next(r for r in recs if r.finding_type == "ai_crawler_blocked")
    canonical = next(x for x in findings if x.check == "canonical")

    # Nothing changed yet: still present.
    before = recheck.run(run_dir, canonical.finding_id, client, browser, emit=lambda m: None)
    assert [r.status for r in before] == ["still present"] and before[0].new_evidence

    # The site is fixed: the same IDs now come back fixed.
    state["fixed"] = True
    after = recheck.run(run_dir, robots_rec.id, client, browser, emit=lambda m: None)
    assert {r.status for r in after} == {"fixed"} and len(after) == len(robots_rec.finding_ids)
    assert recheck.run(run_dir, canonical.finding_id, client, browser, emit=lambda m: None)[0].status == "fixed"

    # AI findings need the LLM; without it they are reported as not checked, not as fixed.
    ai = new_finding("brand_clarity", site + "/", "x", {"missing": ["where"]}, fetched_at=NOW)
    ai.finding_id = "understand-999"
    store.save_findings(run_dir, findings + [ai])
    assert recheck.run(run_dir, "understand-999", client, browser, emit=lambda m: None)[0].status == "not checked"

    lines = (run_dir / "rechecks.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 + len(after) + 1 + 1
    assert client.request_counts and all(m in ("GET", "HEAD") for c in client.request_counts.values() for m in c)


def test_recheck_rejects_unknown_ids(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    store.save_findings(run_dir, one_of_each())
    with pytest.raises(LookupError):
        recheck.resolve(run_dir, "access-999")
    with pytest.raises(LookupError):
        recheck.resolve(run_dir, "rec-99")


def test_same_issue_matching():
    a = f("claim_support", "/about", quote="the best kettle in all of India")
    b = f("claim_support", "/about", quote="best kettle in all of India!")
    c = f("claim_support", "/about", quote="free shipping everywhere")
    assert recheck.same_issue(a, b) and not recheck.same_issue(a, c)
    q1 = f("buyer_questions", "/", question_id="returns")
    assert recheck.same_issue(q1, f("buyer_questions", "/", question_id="returns"))
    assert not recheck.same_issue(q1, f("buyer_questions", "/", question_id="warranty"))
    j = f("jsonld", "/faq", required_type="FAQPage")
    assert not recheck.same_issue(j, f("jsonld", "/faq", required_type="Product"))
