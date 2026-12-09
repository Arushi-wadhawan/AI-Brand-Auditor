"""Day 2 done-when: every planted fault is caught, every control is clean, and no agent
fetch is made on a path robots.txt disallows for that agent."""

from __future__ import annotations

import re
from collections import defaultdict

import pytest

from auditor import pipeline
from auditor.browser import LockedBrowser
from auditor.checks import access
from auditor.checks.base import CheckContext
from auditor.checks.registry import ACCESS_CHECKS
from auditor.models import Page, RunLog
from auditor.robots import Robots
from tests.conftest import methods_seen, user_agents_seen


@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=300) as b:
        yield b


def _by_check(findings):
    out = defaultdict(list)
    for f in findings:
        out[f.check].append(f)
    return out


# --- Faulty site: every planted fault is found -------------------------------------


@pytest.mark.browser
def test_faulty_site_findings(site, client, browser, httpserver):
    audit = pipeline.run_audit(site, 20, "full", client, browser)
    found = _by_check(audit.findings)
    path = lambda url: url.replace(site, "")  # noqa: E731

    # robots_ai_agents: GPTBot (whole site) and CCBot (product pages); the other six are allowed
    robots_f = {f.observed["agent"]: f for f in found["robots_ai_agents"]}
    assert set(robots_f) == {"GPTBot", "CCBot"}
    gpt = robots_f["GPTBot"]
    assert gpt.evidence == "User-agent: GPTBot / Disallow: /"
    assert gpt.url == site + "/robots.txt"
    assert gpt.observed["blocked_count"] == gpt.observed["pages_checked"]
    assert gpt.severity == 2  # training crawler
    assert {path(u) for u in robots_f["CCBot"].observed["blocked_urls"]} == {
        "/products/steel-kettle", "/products/glass-kettle", "/products/copper-kettle"}

    # fetch_as_agent: PerplexityBot gets 403, ClaudeBot a challenge page; the rest get the page
    fetch_f = {f.observed["agent"]: f for f in found["fetch_as_agent"]}
    assert set(fetch_f) == {"PerplexityBot", "ClaudeBot"}
    assert "HTTP 403" in fetch_f["PerplexityBot"].evidence and fetch_f["PerplexityBot"].severity == 3
    assert 'challenge page ("just a moment...")' in fetch_f["ClaudeBot"].evidence
    assert fetch_f["ClaudeBot"].severity == 2

    # No agent fetch where robots.txt disallows that agent; robots-only tokens never sent
    uas = user_agents_seen(httpserver)
    assert not any("GPTBot" in ua for ua, _ in uas)
    assert not any("Google-Extended" in ua for ua, _ in uas)
    assert not any("CCBot" in ua and p.startswith("/products/") for ua, p in uas)
    assert any("CCBot" in ua for ua, _ in uas)  # allowed pages were still tested
    skipped = audit.log.skipped_agent_fetches
    assert any(s["agent"] == "GPTBot" for s in skipped)
    assert any(s["agent"] == "Google-Extended" for s in skipped)

    # js_dependency: only the page whose text is written by JavaScript
    (js,) = found["js_dependency"]
    assert path(js.url) == "/js-only"
    assert "Founded in 2015" in js.evidence and js.observed["coverage"] < 0.3

    # robots_meta: meta noindex on one page, X-Robots-Tag nosnippet for Googlebot on another
    meta = {path(f.url): f for f in found["robots_meta"]}
    assert set(meta) == {"/noindex-page", "/faq"}
    assert 'content="noindex, follow"' in meta["/noindex-page"].evidence
    assert meta["/faq"].evidence == "X-Robots-Tag: googlebot: nosnippet"
    assert meta["/faq"].observed["directives"][0]["agent"] == "googlebot"

    # sitemap: one finding listing exactly the crawled pages the sitemap leaves out
    (sm,) = found["sitemap"]
    assert sm.observed["problem"] == "key_pages_missing"
    assert {path(u) for u in sm.observed["missing"]} == {"/about", "/js-only", "/faq", "/noindex-page"}
    assert sm.observed["skipped_canonical_elsewhere"] == 2  # /pricing and /blog/second-post

    # Nothing else, numbered per area, and the run stayed read-only
    assert set(found) & set(ACCESS_CHECKS) == set(ACCESS_CHECKS)
    access_ids = [f.finding_id for f in audit.findings if f.check in ACCESS_CHECKS]
    assert all(re.fullmatch(r"access-\d{3}", i) for i in access_ids)
    ids = [f.finding_id for f in audit.findings]
    assert len(ids) == len(set(ids))
    assert all(m in ("GET", "HEAD") for m, _ in methods_seen(httpserver))
    assert audit.log.all_methods_read_only()
    assert audit.log.llms_txt["present"] is False and audit.log.llms_txt["status"] == 404


# --- Clean site: every control stays clean -----------------------------------------------


@pytest.mark.browser
def test_clean_site_has_no_findings_at_all(clean_site, client, browser, httpserver):
    audit = pipeline.run_audit(clean_site, 10, "demo", client, browser)
    assert len(audit.crawl.pages) == 5
    assert audit.findings == [], [f"{f.check}: {f.evidence}" for f in audit.findings]
    # every non-robots-only agent fetched the key pages
    uas = " ".join(ua for ua, _ in user_agents_seen(httpserver))
    for token in ("GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "PerplexityBot", "CCBot"):
        assert token in uas
    assert audit.log.llms_txt["present"] is True


# --- Unit tests: decision logic without a browser -------------------------------------------


def _page(url="https://e.com/", raw_text="", rendered_text=None, raw_html="<html></html>", **kw) -> Page:
    return Page(index=0, url=url, final_url=url, status=kw.pop("status", 200), fetched_at="t",
                raw_text=raw_text, rendered_text=rendered_text, raw_html=raw_html, **kw)


def _ctx(pages=(), robots=None, sitemap=None, sitemap_urls=()) -> CheckContext:
    return CheckContext(origin="https://e.com", pages=list(pages),
                        robots=robots or Robots("User-agent: *\nAllow: /\n", 200, "https://e.com/robots.txt"),
                        sitemap=sitemap or {"found": True, "complete": True, "sources": []},
                        sitemap_urls=list(sitemap_urls), run_log=RunLog(site="x", start_url="x", mode="demo",
                                                                        max_pages=10, started_at="t"))


def test_unreachable_robots_blocks_every_agent():
    ctx = _ctx([_page()], robots=Robots(None, 503, "https://e.com/robots.txt"))
    found = access.robots_ai_agents(ctx)
    assert len(found) == 8
    assert all("503" in f.evidence for f in found)


def test_robots_404_blocks_nobody():
    assert access.robots_ai_agents(_ctx([_page()], robots=Robots("nope", 404))) == []


def test_search_agent_block_is_severity_3():
    robots = Robots("User-agent: OAI-SearchBot\nDisallow: /\n", 200, "https://e.com/robots.txt")
    (f,) = access.robots_ai_agents(_ctx([_page()], robots=robots))
    assert f.observed["agent"] == "OAI-SearchBot" and f.severity == 3


@pytest.mark.parametrize("value,expected", [
    ("noindex", [(None, "noindex")]),
    ("googlebot: nosnippet", [("googlebot", "nosnippet")]),
    ("max-snippet: 0, noarchive", [(None, "max-snippet: 0"), (None, "noarchive")]),
    ("GPTBot: noindex, nofollow", [("gptbot", "noindex"), ("gptbot", "nofollow")]),
])
def test_parse_x_robots_tag(value, expected):
    assert access.parse_x_robots_tag(value) == expected


def test_robots_meta_ignores_unrelated_agents_and_harmless_directives():
    html = ('<meta name="robots" content="index, follow, max-snippet:-1">'
            '<meta name="otherbot" content="noindex">')
    page = _page(raw_html=html, headers={"x-robots-tag": "otherbot: noindex"})
    assert access.robots_meta(_ctx([page])) == []


def test_robots_meta_catches_tag_added_by_javascript():
    page = _page(raw_html="<html></html>", rendered_html='<meta name="robots" content="nosnippet">')
    (f,) = access.robots_meta(_ctx([page]))
    assert f.observed["directives"][0]["in"].startswith("rendered only")


def test_text_coverage():
    assert access.text_coverage("a b c d", "a b c d") == 1.0
    assert access.text_coverage("", "a b c d") == 0.0
    assert access.text_coverage("a a", "a a a a") == 0.5  # repeats count


def test_js_dependency_skips_short_pages():
    page = _page(raw_text="", rendered_text="only a few words rendered here")
    assert access.js_dependency(_ctx([page])) == []


def test_block_reason():
    base = _page(raw_text="x" * 500, raw_html="<title>Shop</title><p>" + "x" * 500)
    assert access.block_reason(403, {}, "", base) == "HTTP 403"
    assert access.block_reason(200, {"cf-mitigated": "challenge"}, "", base).startswith("challenge")
    assert access.block_reason(200, {}, "<title>Just a moment...</title>", base).startswith("challenge page")
    assert access.block_reason(200, {}, "<p>tiny</p>", base).startswith("served 4 characters")
    assert access.block_reason(200, {}, base.raw_html, base) is None
    # A marker that is part of the normal page (e.g. a captcha on a contact form) is not a block
    contact = _page(raw_text="y" * 500, raw_html="<script src=recaptcha>captcha</script>" + "y" * 500)
    assert access.block_reason(200, {}, contact.raw_html, contact) is None


def test_missing_sitemap():
    ctx = _ctx([_page()], sitemap={"found": False, "sources": [{"url": "https://e.com/sitemap.xml", "status": 404}]})
    (f,) = access.sitemap(ctx)
    assert f.observed["problem"] == "missing" and "-> 404" in f.evidence


def test_incomplete_sitemap_is_not_judged():
    ctx = _ctx([_page("https://e.com/a")], sitemap={"found": True, "complete": False, "sources": []})
    assert access.sitemap(ctx) == []
    assert any("too large" in n for n in ctx.run_log.notes)


def test_sitemap_match_ignores_www_scheme_and_trailing_slash():
    pages = [_page("https://www.e.com/about/"), _page("https://e.com/")]
    ctx = _ctx(pages, sitemap_urls=["http://e.com/about", "https://e.com"])
    assert access.sitemap(ctx) == []


def test_sitemap_ignores_pages_that_name_another_canonical():
    alias = _page("https://e.com/homepage", raw_html='<link rel="canonical" href="https://e.com/">')
    ctx = _ctx([_page("https://e.com/"), alias], sitemap_urls=["https://e.com/"])
    assert access.sitemap(ctx) == []
