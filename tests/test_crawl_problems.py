"""Crawls that go wrong: refusals, huge sitemap lists, country sections, city redirects and
error screens served with status 200. Local server only; the rules name no real site."""

from __future__ import annotations

import json
import re

import pytest
from werkzeug import Response

from auditor import config, page_state, pipeline, report
from auditor.ai.grounding import Grounder
from auditor.ai.passages import PassageIndex, build_passages
from auditor.ai.tasks import brand_clarity
from auditor.browser import LockedBrowser
from auditor.crawler import _sitemap_rank, crawl, home_of, home_redirect_of
from auditor.models import Page
from auditor.page_types import classify, is_home, locale_section
from tests.conftest import methods_seen
from tests.test_ai import make_llm

TEXT = "<p>" + "Steel kettles made for small kitchens and sold with a two year guarantee. " * 8 + "</p>"


def html(body: str, title: str = "Acme") -> str:
    return f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>"


def serve(httpserver, routes: dict[str, object]) -> str:
    """routes: path -> HTML, XML or text, (body, status) or a redirect '-> /path'. Others give 404."""
    base = httpserver.url_for("/").rstrip("/")

    def handler(request):
        body = routes.get(request.path)
        if body is None:
            return Response("not found", status=404, mimetype="text/html")
        status = 200
        if isinstance(body, tuple):
            body, status = body
        if body.startswith("-> "):
            return Response("", status=302, headers={"Location": body[3:]})
        kind = "application/xml" if request.path.endswith(".xml") else "text/plain" if request.path.endswith(".txt") else "text/html"
        return Response(body.replace("{{BASE}}", base), status=status, mimetype=kind)

    httpserver.expect_request(re.compile("^/.*")).respond_with_handler(handler)
    return base


def urlset(*paths: str) -> str:
    return "<urlset>" + "".join(f"<url><loc>{{{{BASE}}}}{p}</loc></url>" for p in paths) + "</urlset>"


@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=500) as b:
        yield b


# -- refusals --------------------------------------------------------------------------------

@pytest.mark.browser
def test_refused_home_page_stops_before_the_sitemaps(httpserver, client, browser, tmp_path):
    robots = "User-agent: *\nAllow: /\n" + "\n".join(f"Sitemap: {{{{BASE}}}}/s{n}.xml" for n in range(50))
    base = serve(httpserver, {"/robots.txt": robots, "/": (html("Access Denied"), 403)})
    audit = pipeline.run_audit(base, 10, "demo", client, browser, llm=object())  # an AI call would fail
    assert "HTTP 403" in audit.crawl.blocked and audit.log.crawl_blocked == audit.crawl.blocked
    assert not any(p.startswith("/s") for _, p in methods_seen(httpserver))
    assert not any(f.check == "sitemap" for f in audit.findings)  # it was not read, so nothing is claimed
    assert any(s.startswith("crawl:") for s in audit.log.partial_stages)
    run_dir = pipeline.save(audit, tmp_path)
    report.build(run_dir)
    handoff = (run_dir / "HANDOFF.md").read_text(encoding="utf-8")
    assert "Nothing was audited" in handoff and "No findings: nothing to change" not in handoff


@pytest.mark.browser
def test_start_page_that_answers_is_audited_even_if_home_refuses(httpserver, client, browser):
    base = serve(httpserver, {"/": (html("no"), 403), "/pricing": html("<h1>Pricing</h1>" + TEXT)})
    result = crawl(base + "/pricing", 5, client, browser)
    assert result.blocked is None and any(p.final_url.endswith("/pricing") for p in result.pages)


@pytest.mark.parametrize("status,body,refused", [
    (403, "", True), (429, "", True), (503, "", True), (None, "", True),
    (200, "<title>Just a moment...</title>Checking your browser", True),
    (200, "<script src='/cdn-cgi/challenge-platform/x.js'></script>Welcome to Acme", False),  # ordinary page
    (200, "<h1>Captcha tools compared</h1>" + TEXT * 3, False),  # an article about them
    (404, "not found", False),
])
def test_refusal(status, body, refused):
    from auditor.html_text import visible_text

    assert bool(page_state.refusal(status, {}, body, visible_text(body))) is refused


# -- sitemaps and sections -------------------------------------------------------------------

@pytest.mark.browser
def test_listed_sitemaps_are_capped_and_progress_is_shown(httpserver, client, browser):
    robots = "User-agent: *\nAllow: /\n" + "\n".join(f"Sitemap: {{{{BASE}}}}/s{n}.xml" for n in range(40))
    routes = {f"/s{n}.xml": urlset(f"/page-{n}") for n in range(40)}
    base = serve(httpserver, {"/robots.txt": robots, "/": html(TEXT), **routes})
    events = []
    result = crawl(base, 1, client, browser, on_event=events.append)
    read = [p for _, p in methods_seen(httpserver) if p.endswith(".xml")]
    assert len(read) == config.MAX_LISTED_SITEMAPS and result.sitemap["complete"] is False
    assert sum(e["message"].startswith("sitemap ") for e in events) == len(read)


@pytest.mark.browser
def test_crawl_stays_in_the_section_that_was_typed(httpserver, client, browser):
    names = ["au/en/sitemap_au-en.xml", "de/sitemap_de-de.xml", "in/sitemap_in-en.xml", "sitemap_pages.xml"]
    robots = "User-agent: *\nAllow: /\n" + "\n".join(f"Sitemap: {{{{BASE}}}}/{n}" for n in names)
    base = serve(httpserver, {
        "/robots.txt": robots,
        "/in/en/": html(TEXT + "<a href='/in/en/about'>About</a><a href='/au/en/about'>Australia</a>", "Acme India"),
        "/in/sitemap_in-en.xml": urlset("/in/en/", "/in/en/kettles"),
        "/sitemap_pages.xml": urlset("/in/en/pricing", "/au/en/pricing"),
        "/in/en/about": html("<h1>About</h1>" + TEXT), "/in/en/kettles": html("<h1>Kettles</h1>" + TEXT),
        "/in/en/pricing": html("<h1>Pricing</h1>" + TEXT),
    })
    result = crawl(base + "/in/en/", 10, client, browser)
    paths = {p.final_url.replace(base, "") for p in result.pages}
    asked = {p for _, p in methods_seen(httpserver)}
    assert result.section == "/in/en" and {"/in/en/about", "/in/en/kettles", "/in/en/pricing"} <= paths
    assert not any(p.startswith(("/au", "/de")) for p in asked) and "/" not in asked
    assert result.pages[0].page_type == "home" and result.pages[0].final_url == base + "/in/en/"
    assert all("/au/" not in u for u in result.sitemap_urls) and result.sitemap["complete"]
    assert any(n.startswith("section: only pages under /in/en/") for n in result.notes)


def test_section_and_home_of_a_url():
    assert locale_section("https://s.test/in/en/men") == "/in/en"
    assert locale_section("https://s.test/en-gb/") == "/en-gb"
    assert locale_section("https://s.test/products/x") == "" == locale_section("https://s.test/")
    assert home_of("https://s.test/in/en/men") == "https://s.test/in/en/"
    assert home_of("https://s.test/pricing") == "https://s.test/"
    assert is_home("https://s.test/in/en/") and not is_home("https://s.test/in/en/men")


@pytest.mark.parametrize("path,section,rank", [
    ("/in/en/sitemap.xml", "/in/en", 0), ("/in/sitemap_in-en_1.xml", "/in/en", 1), ("/in/sitemap.xml", "/in/en", 1),
    ("/sitemap_en-in.xml", "/in/en", 1), ("/sitemap_in-en.xml", "/in", 1), ("/sitemap_products.xml", "/in/en", 2),
    ("/au/en/sitemap.xml", "/in/en", 3), ("/sitemap_au-en.xml", "/in/en", 3), ("/au/en/sitemap.xml", "", 0),
])
def test_sitemap_rank(path, section, rank):
    assert _sitemap_rank("https://s.test" + path, section) == rank


# -- home page redirected to one city or region ----------------------------------------------

@pytest.mark.browser
def test_city_redirect_is_reported(httpserver, client, browser):
    base = serve(httpserver, {"/": "-> /springfield", "/springfield": html(TEXT)})
    result = crawl(base, 3, client, browser)
    assert result.home_redirect == {"from": base + "/", "to": base + "/springfield"}
    assert result.pages[0].page_type == "home" and any("redirected us to" in n for n in result.notes)


def _page(index, url, final, body, ptype="home"):
    from auditor.html_text import visible_text

    return Page(index=index, url=url, final_url=final, status=200, page_type=ptype, fetched_at="t",
                raw_html=html(body), raw_text=visible_text(body))


@pytest.mark.parametrize("final,moved", [("https://s.test/", False), ("https://www.s.test/index.html", False),
                                         ("https://s.test/springfield", True), ("https://s.test/en-gb/", True)])
def test_home_redirect(final, moved):
    assert bool(home_redirect_of(_page(0, "https://s.test/", final, TEXT), "https://s.test")) is moved


@pytest.mark.parametrize("final,unverified", [("https://s.test/springfield", True), ("https://s.test/", False)])
def test_location_from_a_redirected_home_page_is_unverified(tmp_path, final, unverified):
    pages = [_page(0, "https://s.test/", final, "<p>Acme sells home repairs at your doorstep in Springfield.</p>")]
    passages = build_passages(pages)

    def transport(messages, name, schema, strict):
        said = dict(stated=True, answer="Springfield", quote="at your doorstep in Springfield", passage_id="p-0-1")
        what = dict(said, answer="repairs", quote="Acme sells home repairs at your doorstep")
        return json.dumps(dict(brand_name="Acme", what=what, who_for=dict(what), where=said,
                               business_kind="services", draft_summary="")), 10

    out, _, _ = brand_clarity.run(pages, PassageIndex(passages), make_llm(transport, tmp_path), Grounder.of(passages))
    where = next(r for r in out.results if r["part"] == "where")
    assert where["status"] == "grounded" and bool(where.get("unverified")) is unverified
    assert not any(r.get("unverified") for r in out.results if r["part"] != "where")


# -- error screens served with status 200 ----------------------------------------------------

BREAKS = """<script>fetch('/api/content', {method: 'POST'}).catch(() => {
  document.body.innerHTML = '<p>Something went wrong</p><p>Please try again later</p>'; });</script>"""


@pytest.mark.browser
def test_error_screens_are_not_read_as_content(httpserver, client, browser):
    base = serve(httpserver, {
        "/": html(TEXT + "<a href='/about'>About</a><a href='/services'>Services</a><a href='/blank'>Blank</a>"),
        "/about": html("<p>Loading</p>" + BREAKS, "About"),
        "/services": html("<h1>Services</h1>" + TEXT + BREAKS, "Services"),
        "/blank": html("<script>fetch('/api/x', {method: 'POST'}).catch(() => {})</script>", "Blank"),
    })
    result = crawl(base, 10, client, browser)
    by_path = {p.final_url.replace(base, ""): p for p in result.pages}
    reasons = {s["url"].replace(base, ""): s["reason"] for s in result.skipped}
    assert 'shows an error ("Something went wrong")' in reasons["/about"] and "blocked 1 request" in reasons["/about"]
    assert "did not load" in reasons["/blank"]
    services = by_path["/services"]  # the served HTML had the content: that is what gets audited
    assert services.rendered_text is None and "two year guarantee" in services.raw_text
    assert "HTML as served was used" in services.render_error
    assert {"/about", "/blank"}.isdisjoint(by_path)
    assert any(n.startswith("error pages: 2") for n in result.notes)
    assert all(m in ("GET", "HEAD") for m, _ in methods_seen(httpserver))


@pytest.mark.parametrize("text,is_error", [
    ("Something went wrong Please check your network", True), ("Oops! Page not found. Go home", True),
    ("Page can’t be displayed", True), ("Our kettles are made of steel", False), ("", False),
    ("What to do when something went wrong with a kettle. " + "We repair it free of charge. " * 30, False),
])
def test_error_phrase(text, is_error):
    assert bool(page_state.error_phrase(text)) is is_error


# -- page type when a CMS marks every page og:type=article -----------------------------------

@pytest.mark.parametrize("path,expected", [
    ("/pricing/", "pricing"), ("/about-us/contact/", "about"), ("/collections/kettles", "category"),
    ("/blog/pricing", "blog"), ("/resources/case-study", "blog"), ("/some-story", "blog"),
])
def test_og_article_does_not_override_a_clear_url(path, expected):
    assert classify("https://s.test" + path, [], "article") == expected
