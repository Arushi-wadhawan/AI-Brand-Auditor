"""Read-only test 1 (spec): a POST through the client is refused before it is sent."""

from __future__ import annotations

import time

import pytest

from auditor.safe_client import ReadOnlyViolation, SafeClient, TooManyRedirects
from tests.conftest import methods_seen


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "post"])
def test_write_methods_refused_and_never_sent(site, client, httpserver, method):
    with pytest.raises(ReadOnlyViolation):
        client.request(method, site + "/about")
    assert methods_seen(httpserver) == []
    assert client.request_counts == {}


def test_inner_httpx_client_cannot_post_either(site, client, httpserver):
    # Defence in depth: the request hook refuses even if someone bypasses request().
    with pytest.raises(ReadOnlyViolation):
        client._client.post(site + "/about", data={"a": "1"})
    assert methods_seen(httpserver) == []


def test_get_and_head_are_sent_and_counted(site, client, httpserver):
    assert client.get(site + "/about").status == 200
    head = client.head(site + "/about")
    assert head.status == 200 and head.content == b""
    assert methods_seen(httpserver) == [("GET", "/about"), ("HEAD", "/about")]
    (counts,) = client.request_counts.values()
    assert counts == {"GET": 1, "HEAD": 1}


def test_no_cookies_kept_between_requests(site, client):
    client.get(site + "/set-cookie")
    assert client.get(site + "/echo-cookie").text == ""


def test_redirect_followed_with_get_and_counted(site, client, httpserver):
    res = client.get(site + "/redirect")
    assert res.status == 200 and res.final_url.endswith("/about")
    assert res.redirects == [site + "/redirect"]
    assert methods_seen(httpserver) == [("GET", "/redirect"), ("GET", "/about")]


def test_redirect_loop_stops(site, client):
    with pytest.raises(TooManyRedirects):
        client.get(site + "/redirect-loop")


def test_own_user_agent_and_override(site, client):
    assert client.get(site + "/echo-ua").text.startswith("AIVisibilityAudit/")
    assert client.get(site + "/echo-ua", user_agent="GPTBot/1.2").text == "GPTBot/1.2"


def test_rate_limit_spaces_requests_to_same_host(site):
    with SafeClient(min_interval=0.4) as slow:
        t0 = time.monotonic()
        slow.get(site + "/about")
        slow.get(site + "/pricing")
        assert time.monotonic() - t0 >= 0.4
