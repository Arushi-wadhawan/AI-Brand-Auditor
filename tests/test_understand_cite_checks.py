"""Day 3 done-when: every planted Understand and Cite fault is caught, every control page is
clean (the clean site's zero-findings test is in test_access_checks.py), and any check
runs alone on one URL."""

from __future__ import annotations

import re
from collections import defaultdict

import pytest

from auditor import pipeline, store
from auditor.browser import LockedBrowser
from auditor.checks import cite, facts, understand
from auditor.checks.base import CheckContext
from auditor.checks.registry import CHECKS, run_checks
from auditor.finding_types import TECHNICAL_CHECKS
from auditor.models import ImgAlt, Page, RunLog
from auditor.robots import Robots


@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=300) as b:
        yield b


def _by_page(findings, site, check):
    out = defaultdict(list)
    for f in findings:
        if f.check == check:
            out[f.url.replace(site, "") or "/"].append(f)
    return {k: v[0] for k, v in out.items()}


@pytest.mark.browser
def test_faulty_site_understand_and_cite_findings(site, client, browser, tmp_path):
    audit = pipeline.run_audit(site, 20, "full", client, browser)
    f = audit.findings

    # jsonld: home Organization without url, Product without offers, Product added by JS,
    # BlogPosting with a headline only, a block that does not parse
    jl = _by_page(f, site, "jsonld")
    assert set(jl) == {"/", "/products/copper-kettle", "/products/glass-kettle", "/blog/first-post", "/faq"}
    assert jl["/"].observed["missing_properties"] == ["url"]
    assert "missing offers" in jl["/products/copper-kettle"].evidence
    assert jl["/products/glass-kettle"].observed["in"] == "rendered only"
    assert set(jl["/blog/first-post"].observed["missing_properties"]) == {"datePublished", "author"}
    assert "does not parse" in jl["/faq"].evidence and "no FAQPage" in jl["/faq"].evidence

    # meta_headings: about has no description and two H1s; faq jumps from H1 to H3
    mh = _by_page(f, site, "meta_headings")
    assert set(mh) == {"/about", "/faq"}
    assert "no meta description" in mh["/about"].evidence and "2 different H1s" in mh["/about"].evidence
    assert 'H1 "Frequently asked questions" is followed by H3' in mh["/faq"].evidence

    # facts (type 8): price only in JSON-LD; price only in an image alt (heuristic); the
    # steel kettle and pricing pages state the price in text
    fx = _by_page(f, site, "facts_in_text")
    assert set(fx) == {"/products/glass-kettle", "/products/copper-kettle"}
    assert fx["/products/glass-kettle"].observed["price_found_in"].startswith("structured data")
    assert not fx["/products/glass-kettle"].heuristic
    copper = fx["/products/copper-kettle"]
    assert copper.observed["price_found_in"] == "image alt text" and copper.heuristic
    assert "₹2,499" in copper.evidence and copper.finding_type == "no_price_in_text"
    assert "1.2 litre" in copper.observed["specs_in_text"]
    assert not any(x.check == "facts_numeric" for x in f)  # one problem, one finding

    # canonical: missing on copper; pricing points to home; second post points to another
    # working page of the site, which is allowed
    cn = _by_page(f, site, "canonical")
    assert set(cn) == {"/products/copper-kettle", "/pricing"}
    assert cn["/products/copper-kettle"].evidence == "no canonical URL"
    assert "points to the home page" in cn["/pricing"].evidence

    # author_date: first post has neither; second post has both; the blog index is a list
    ad = _by_page(f, site, "author_date")
    assert set(ad) == {"/blog/first-post"}
    assert ad["/blog/first-post"].observed["missing"] == ["an author or organisation", "a date"]

    # entity_details: one site-level finding, on the home page, naming the profile it links to
    (ent,) = [x for x in f if x.check == "entity_details"]
    assert ent.url.rstrip("/") == site and ent.observed["missing"] == ["address", "sameAs"]
    assert "instagram.com/acmekettles" in ent.evidence

    # areas and IDs; page types recorded
    for x in f:
        assert re.fullmatch(rf"{x.area}-\d{{3}}", x.finding_id)
    assert {x.area for x in f} == {"access", "understand", "cite"}
    assert audit.log.page_types["product"] == 3 and audit.log.page_types["blog"] == 3

    # Done-when: all 13 checks ran and findings.json was written
    assert sorted(CHECKS) == sorted(TECHNICAL_CHECKS) and len(CHECKS) == 13
    assert not audit.log.partial_stages, audit.log.notes
    run_dir = pipeline.save(audit, tmp_path)
    saved = store.load_findings(run_dir)
    assert [x.finding_id for x in saved] == [x.finding_id for x in f]

    # Any check runs alone, on one URL, from the saved run with no network
    ctx = store.load_context(run_dir)
    assert ctx.client is None
    one = run_checks(ctx, names=["canonical"], url=site + "/pricing")
    assert [(x.check, x.url.replace(site, "")) for x in one] == [("canonical", "/pricing")]
    assert run_checks(ctx, names=["facts_numeric"], url=site + "/products/copper-kettle")[0].heuristic
    assert run_checks(ctx, names=["meta_headings"], url=site + "/products/steel-kettle") == []
    # a site check still sees every page, then keeps the findings for that URL
    assert len(run_checks(ctx, names=["entity_details"], url=site + "/")) == 1
    assert run_checks(ctx, names=["entity_details"], url=site + "/about") == []
    with pytest.raises(LookupError):
        run_checks(ctx, names=["canonical"], url=site + "/not-crawled")
    with pytest.raises(KeyError):
        run_checks(ctx, names=["no_such_check"])


# --- Unit tests --------------------------------------------------------------------------------


def _page(url="https://e.com/p", html="<html></html>", page_type="other", *, rendered=None, text=None,
          jsonld=None, img_alts=(), headers=None) -> Page:
    from auditor import html_text
    objs, errs = html_text.extract_jsonld(rendered or html)
    return Page(index=0, url=url, final_url=url, status=200, fetched_at="t", page_type=page_type,
                raw_html=html, rendered_html=rendered, raw_text=text if text is not None else html_text.visible_text(html),
                rendered_text=None, jsonld=jsonld if jsonld is not None else objs, jsonld_errors=errs,
                img_alts=list(img_alts), headers=headers or {})


def _ctx(*pages) -> CheckContext:
    return CheckContext(origin="https://e.com", pages=list(pages),
                        robots=Robots("User-agent: *\nDisallow: /private/\n", 200, "https://e.com/robots.txt"),
                        sitemap={"found": True, "complete": True}, sitemap_urls=[],
                        run_log=RunLog(site="x", start_url="x", mode="demo", max_pages=10, started_at="t"))


def _ld(obj: str) -> str:
    return f'<script type="application/ld+json">{obj}</script>'


@pytest.mark.parametrize("ld,ok", [
    ('{"@type":"Product","name":"K","offers":{"@type":"Offer","price":"9","priceCurrency":"USD"}}', True),
    ('{"@type":"Product","name":"K","offers":{"@type":"AggregateOffer","lowPrice":"9","priceCurrency":"USD"}}', True),
    ('{"@type":"ProductGroup","name":"K","hasVariant":[{"@type":"Product","offers":{"price":"9","priceCurrency":"EUR"}}]}', True),
    ('{"@graph":[{"@type":"WebPage"},{"@type":"Product","name":"K","offers":{"price":"9","priceCurrency":"GBP"}}]}', True),
    ('{"@type":"Product","name":"K","offers":{"@type":"Offer","price":"9"}}', False),  # no currency
    ('{"@type":"Product","name":"K"}', False),
])
def test_product_jsonld_requirements(ld, ok):
    page = _page(html=_ld(ld), page_type="product")
    assert (understand.jsonld(_ctx(page)) == []) is ok


def test_home_accepts_any_organization_subtype_at_any_depth():
    ld = '{"@type":"WebSite","publisher":{"@type":"HomeGoodsStore","name":"A","url":"https://e.com"}}'
    assert understand.jsonld(_ctx(_page("https://e.com/", _ld(ld), "home"))) == []


def test_jsonld_not_required_on_other_page_types():
    for ptype in ("about", "category", "pricing", "other"):
        assert understand.jsonld(_ctx(_page(page_type=ptype))) == []


def test_heading_rules():
    good = "<title>T</title><meta name=description content=D><h1>A</h1><h2>B</h2><h3>C</h3><h2>D</h2>"
    assert understand.meta_headings(_ctx(_page(html=good))) == []
    (f,) = understand.meta_headings(_ctx(_page(html="<title>T</title><meta name=description content=D><h2>x</h2>")))
    assert f.evidence == "no H1"
    # skips outside the marked main content (a footer widget) are not judged
    footer = good + "<main><h1>A</h1><h2>B</h2></main><footer><h2>X</h2><h5>Y</h5></footer>"
    footer = footer.replace("<h1>A</h1><h2>B</h2><h3>C</h3><h2>D</h2>", "", 1)
    assert understand.meta_headings(_ctx(_page(html=footer))) == []
    # svg <title> is not a second page title
    svg = good + "<svg><title>icon</title></svg>"
    assert understand.meta_headings(_ctx(_page(html=svg))) == []


def test_h1_duplicates_empty_description_and_empty_headings():
    html = ("<title>T</title><meta name=description content=''><h1>Shoe</h1><h1>Shoe</h1>"
            "<h2>A</h2><h4></h4><h3>B</h3>")
    (f,) = understand.meta_headings(_ctx(_page(html=html)))
    assert f.evidence == "meta description is empty"  # same H1 twice and an empty H4 are not issues


def test_title_added_by_javascript_is_reported():
    raw = "<meta name=description content=D><h1>A</h1>"
    (f,) = understand.meta_headings(_ctx(_page(html=raw, rendered="<title>T</title>" + raw)))
    assert "added by JavaScript" in f.evidence


@pytest.mark.parametrize("text,has_price", [
    ("Price: ₹1,499", True), ("Rs. 999/-", True), ("From $19/mo", True), ("19,99 €", True),
    ("USD 1,200.50", True), ("1499 INR", True), ("Founded in 2015", False), ("Call 1800 123 456", False),
    ("We have 3 stores in 12 cities", False),
])
def test_price_pattern(text, has_price):
    assert bool(facts.prices_in(text)) is has_price


def test_spec_pattern():
    assert facts.specs_in("1.5 litre kettle, 200 g, 128 GB, 2000 W") == ["1.5 litre", "200 g", "128 GB", "2000 W"]
    assert facts.specs_in("open in 2 days, the 5 in the box") == []


def test_no_price_anywhere_is_not_heuristic():
    (f,) = facts.facts_in_text(_ctx(_page(html="<p>Ask us for a quote.</p>", page_type="pricing")))
    assert f.observed["price_found_in"] is None and not f.heuristic


def test_price_in_image_file_name_is_heuristic():
    page = _page(html="<p>Our plans</p>", page_type="pricing", img_alts=[ImgAlt(src="/img/price-list-2026.png", alt="")])
    (f,) = facts.facts_in_text(_ctx(page))
    assert f.observed["price_found_in"] == "image file name" and f.heuristic


def test_price_check_only_on_product_and_pricing_pages():
    assert facts.facts_in_text(_ctx(_page(html="<p>No price</p>", page_type="about"))) == []


@pytest.mark.parametrize("page,target,problem", [
    ("https://e.com/a", "https://e.com/a/", None),                      # trailing slash
    ("https://e.com/a?colour=red", "https://e.com/a", None),            # variant -> base page
    ("https://e.com/a", "https://e.com/b", None),                       # deliberate consolidation
    ("https://e.com/a", "https://other.com/a", "another site"),
    ("https://e.com/a", "http://e.com/a", "http version"),
    ("https://www.e.com/a", "https://e.com/a", "another host name"),
    ("https://e.com/a", "https://e.com/", "home page"),
    ("https://e.com/a", "https://e.com/private/x", "robots.txt disallows"),
])
def test_canonical_rules(page, target, problem):
    robots = Robots("User-agent: *\nDisallow: /private/\n", 200)
    got = cite.canonical_problem(page, target, {}, robots)
    assert (got is None) if problem is None else (problem in got)


def test_canonical_to_broken_page_and_from_redirected_home():
    robots = Robots("", 404)
    gone = _page("https://e.com/old")
    gone.status = 404
    assert "HTTP 404" in cite.canonical_problem("https://e.com/a", "https://e.com/old", {cite._key(gone.final_url): gone}, robots)
    # the start page redirected to /international and declares / canonical: that is fine
    assert cite.canonical_problem("https://e.com/international", "https://e.com/", {}, robots, is_home=True) is None


def test_canonical_from_link_header_and_conflicting_tags():
    hdr = _page(headers={"link": '<https://e.com/p>; rel="canonical"'})
    assert cite.canonical(_ctx(hdr)) == []
    two = _page(html='<link rel="canonical" href="/p"><link rel="canonical" href="/q">')
    (f,) = cite.canonical(_ctx(two))
    assert "2 different canonical URLs" in f.evidence


@pytest.mark.parametrize("html,missing", [
    ("<p>Written by Asha Rao on 12 March 2026</p>", []),
    ('<meta name="author" content="A"><time datetime="2026-01-01">Jan</time><p>text</p>', []),
    ("<p>Updated 2026-03-12</p>", ["an author or organisation"]),
    ("<p>by the river</p>", ["a date"]),  # 'by' + lower-case word is not a byline
])
def test_author_date_signals(html, missing):
    found = cite.author_date(_ctx(_page(html=html, page_type="blog")))
    assert (found[0].observed["missing"] if found else []) == (missing or [])


def test_author_date_skips_listing_and_home_pages():
    listing = "".join(f'<a href="https://e.com/blog/p{i}">p{i}</a>' for i in range(3))
    assert cite.author_date(_ctx(_page("https://e.com/blog", listing, "blog"))) == []
    home_with_posts = _ld('{"@type":"ItemList","itemListElement":[{"@type":"BlogPosting","headline":"x"}]}')
    assert cite.author_date(_ctx(_page("https://e.com/", home_with_posts, "home"))) == []


def test_entity_details_combines_pages():
    home = _page("https://e.com/", _ld('{"@type":"Organization","name":"A","sameAs":["https://x.com/a"]}'), "home")
    about = _page("https://e.com/about", _ld('{"@type":"LocalBusiness","name":"A","address":"1 Main St"}'), "about")
    assert cite.entity_details(_ctx(home, about)) == []
    (f,) = cite.entity_details(_ctx(_page("https://e.com/", "<p>hi</p>", "home")))
    assert f.observed["missing"] == ["name", "address", "sameAs"] and "No Organization JSON-LD" in f.evidence


def test_page_with_home_text_may_name_home_canonical():
    home = _page("https://e.com/", "<p>" + "kettles for every kitchen " * 20 + "</p>", "home")
    alias = _page("https://e.com/homepage", '<link rel="canonical" href="https://e.com/"><p>'
                  + "kettles for every kitchen " * 20 + "</p>")
    other = _page("https://e.com/x", '<link rel="canonical" href="https://e.com/"><p>a different page</p>')
    found = {f.url for f in cite.canonical(_ctx(home, alias, other)) if "home page" in f.evidence}
    assert found == {"https://e.com/x"}


@pytest.mark.parametrize("url,listing", [
    ("https://e.com/insights", True), ("https://e.com/docs/insights", True), ("https://e.com/blogs/news", True),
    ("https://e.com/blog.html", True), ("https://e.com/blogs/news/how-we-make-shoes", False),
    ("https://e.com/insights/q3-report", False),
])
def test_section_root_is_not_an_article(url, listing):
    from auditor.checks.base import is_listing_page
    assert is_listing_page(_page(url, "<p>text</p>", "blog")) is listing


def test_singular_plan_is_not_pricing():
    from auditor.page_types import guess_from_url
    assert guess_from_url("https://e.com/plan") == "other"
    assert guess_from_url("https://e.com/plans") == "pricing"


def test_author_date_evidence_wording():
    (f,) = cite.author_date(_ctx(_page("https://e.com/blog/x", "<p>plain words</p>", "blog")))
    assert f.evidence == "Article page names no author or organisation and shows no date in its text, meta tags or JSON-LD"
