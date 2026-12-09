import pytest

from auditor.page_types import classify, guess_from_url

B = "https://shop.example"


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/", "home"),
        ("/index.html", "home"),
        ("/products/steel-kettle", "product"),
        ("/p/12345", "product"),
        ("/products", "category"),
        ("/collections/kettles", "category"),
        ("/pricing", "pricing"),
        ("/plans", "pricing"),
        ("/faq", "faq"),
        ("/blog/descaling", "blog"),
        ("/about-us", "about"),
        ("/contact", "about"),
        ("/en/contact-form.html", "about"),
        ("/terms", "other"),
    ],
)
def test_guess_from_url(path, expected):
    assert guess_from_url(B + path) == expected


def test_jsonld_beats_url():
    assert classify(B + "/terms", ["Product"]) == "product"
    assert classify(B + "/x", ["FAQPage"]) == "faq"
    assert classify(B + "/x", ["BlogPosting"]) == "blog"


def test_listing_with_embedded_products_is_category():
    assert classify(B + "/kettles", ["ItemList", "Product"]) == "category"


@pytest.mark.parametrize("path", ["/en.html", "/en-us/", "/en/index.html", "/in"])
def test_locale_home_paths(path):
    assert classify(B + path) == "home"


def test_faq_markup_does_not_override_url():
    # Common pattern: category and product pages carry FAQPage blocks as a side section.
    assert classify(B + "/en/c/all-products/face-care.html", ["FAQPage", "Question"]) == "category"
    assert classify(B + "/en/p/h2o.html", ["ProductGroup", "FAQPage"]) == "product"
    assert classify(B + "/en/landing/gift-guide.html", ["FAQPage"]) == "faq"


def test_page_typed_from_top_level_jsonld_only():
    from auditor.html_text import jsonld_main_types

    paywalled_article = [{"@type": "NewsArticle", "headline": "x",
                          "isPartOf": {"@type": ["CreativeWork", "Product"], "name": "Subscription"}}]
    assert jsonld_main_types(paywalled_article) == ["NewsArticle"]
    assert classify(B + "/film/2026/dec/09/review", jsonld_main_types(paywalled_article)) == "blog"
    graph = [{"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {"@type": "Product"}]}]
    assert jsonld_main_types(graph) == ["WebPage", "Product"]


def test_og_type_and_headings_fallbacks():
    assert classify(B + "/x", [], "product") == "product"
    assert classify(B + "/x", [], None, ["Frequently asked questions"]) == "faq"
    assert classify(B + "/x", [], None, ["Hello"]) == "other"
