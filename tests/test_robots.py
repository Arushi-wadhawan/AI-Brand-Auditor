from auditor.robots import Robots

TXT = """
# comment
User-agent: *
Disallow: /private/
Allow: /private/press/
Disallow: /*?session=
Disallow: /*.pdf$
Disallow:

User-agent: GPTBot
User-agent: CCBot
Disallow: /

User-agent: ClaudeBot
Disallow: /checkout
Crawl-delay: 5
Allow: /checkout/help

Sitemap: https://example.com/sitemap.xml
"""

R = Robots(TXT, 200, "https://example.com/robots.txt")
U = "https://example.com"


def test_star_group_rules():
    assert R.can_fetch("AIVisibilityAudit", U + "/")
    assert not R.can_fetch("AIVisibilityAudit", U + "/private/x")
    assert R.can_fetch("AIVisibilityAudit", U + "/private/press/kit")  # longer Allow wins


def test_wildcards_and_end_anchor():
    assert not R.can_fetch("x", U + "/cart?session=1")
    assert not R.can_fetch("x", U + "/files/a.pdf")
    assert R.can_fetch("x", U + "/files/a.pdf?download=1")  # $ anchors at end


def test_named_group_replaces_star_and_shared_group_lines():
    assert not R.can_fetch("GPTBot", U + "/")
    assert not R.can_fetch("ccbot", U + "/about")  # case-insensitive
    assert R.can_fetch("ClaudeBot", U + "/private/x")  # star rules do not apply to a named agent
    assert not R.can_fetch("ClaudeBot", U + "/checkout/pay")
    assert R.can_fetch("ClaudeBot", U + "/checkout/help")  # crawl-delay did not end the group


def test_decide_returns_evidence():
    allowed, rule, group = R.decide("GPTBot", U + "/products")
    assert not allowed and str(rule) == "Disallow: /" and group == "gptbot"
    assert rule.line > 0


def test_tie_goes_to_allow():
    r = Robots("User-agent: *\nDisallow: /a\nAllow: /a\n", 200)
    assert r.can_fetch("x", "https://e.com/a")


def test_robots_txt_itself_always_allowed():
    assert R.can_fetch("GPTBot", U + "/robots.txt")


def test_status_handling():
    assert Robots(None, 404).can_fetch("x", U + "/anything")  # unavailable -> allow
    assert not Robots(None, 503).can_fetch("x", U + "/")  # unreachable -> disallow
    assert not Robots(None, None).can_fetch("x", U + "/")  # no response -> disallow


def test_sitemaps_and_agents():
    assert R.sitemaps == ["https://example.com/sitemap.xml"]
    assert {"gptbot", "ccbot", "claudebot", "*"} <= R.declared_agents
