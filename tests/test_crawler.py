"""Crawler end to end on the local fixture site (no internet)."""

from __future__ import annotations

import json

import pytest

from auditor import store
from auditor.browser import LockedBrowser
from auditor.crawler import crawl
from tests.conftest import methods_seen

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def browser():
    with LockedBrowser(settle_ms=500) as b:
        yield b


def test_crawl_fixture_site(site, client, browser, httpserver, tmp_path):
    events = []
    result = crawl(site + "/", 10, client, browser, on_event=events.append)
    by_path = {p.final_url.replace(site, ""): p for p in result.pages}

    # Selection: home first, varied types, robots and non-page links respected
    assert result.pages[0].page_type == "home"
    assert {"/products/steel-kettle", "/pricing", "/about", "/js-only", "/blog/first-post"} <= set(by_path)
    assert "/private/secret" not in by_path
    assert not any(path.endswith(".pdf") for path in by_path)
    assert all("elsewhere.example" not in p.final_url for p in result.pages)
    assert any(s["url"].endswith("/private/secret") for s in result.skipped)
    assert not any(path.startswith("/private") for _, path in methods_seen(httpserver))

    # Page types from JSON-LD and URL
    assert by_path["/products/steel-kettle"].page_type == "product"
    assert by_path["/blog/first-post"].page_type == "blog"
    assert by_path["/pricing"].page_type == "pricing"
    assert by_path["/about"].page_type == "about"

    # Raw vs rendered text
    js = by_path["/js-only"]
    assert "Founded in 2015" not in js.raw_text
    assert "Founded in 2015" in js.rendered_text

    # Evidence captured for later checks
    product = by_path["/products/steel-kettle"]
    assert product.page_hash.startswith("sha256:")
    assert "Product" in product.jsonld_types
    assert any("₹1,499" in a.alt for a in product.img_alts)

    # Sitemap URL that 404s is kept with its status, not rendered
    gone = by_path["/old-page"]
    assert gone.status == 404 and gone.rendered_text is None

    # Utility pages are skipped; each skipped URL is reported once
    assert "/search" not in by_path and "/cart" not in by_path
    reasons = {s["url"].replace(site, ""): s["reason"] for s in result.skipped}
    assert reasons["/search?q=kettle"].startswith("utility page")
    assert reasons["/cart"].startswith("utility page")
    assert [s["url"] for s in result.skipped].count(site + "/private/secret") == 1
    assert not any(p in ("/search", "/cart") for _, p in methods_seen(httpserver))

    # Shared scripts and stylesheets are fetched once for the whole crawl, not once per page
    fetched = [p for _, p in methods_seen(httpserver)]
    assert fetched.count("/static/site.js") == 1 and fetched.count("/static/site.css") == 1
    assert browser.asset_cache_hits >= 4  # served from memory for the other pages

    # A second URL for the home page is not crawled again
    assert "/en" not in by_path
    assert any(s["url"].endswith("/en") and "home page" in s["reason"] for s in result.skipped)

    assert result.robots.mode == "parsed" and result.sitemap["found"]
    assert events and events[-1]["pages_fetched"] == len(result.pages)

    # Run folder round trip: HTML in files, not in pages.json
    run_dir = store.new_run_dir(tmp_path, result.origin, __import__("datetime").datetime(2026, 12, 10, 10, 42))
    assert ":" not in run_dir.name
    store.save_crawl(run_dir, result)
    raw_json = json.loads((run_dir / "pages.json").read_text(encoding="utf-8"))
    assert "raw_html" not in raw_json[0] and raw_json[0]["raw_html_file"]
    reloaded = store.load_pages(run_dir)
    assert reloaded[0].raw_html == result.pages[0].raw_html


def test_respects_max_pages(site, client, browser):
    assert len(crawl(site, 3, client, browser).pages) == 3
