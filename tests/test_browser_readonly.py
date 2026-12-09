"""Read-only test 2 (spec): a page that submits a form on load is blocked by the browser."""

from __future__ import annotations

import pytest

from auditor.browser import BrowserNotInstalled, LockedBrowser
from tests.conftest import methods_seen

pytestmark = pytest.mark.browser


def test_page_cannot_send_writes(site, httpserver):
    with LockedBrowser(settle_ms=1500) as browser:
        result = browser.render(site + "/readonly/autosubmit")

    sent = methods_seen(httpserver)
    assert sent, "the page itself should have been fetched"
    assert all(method in ("GET", "HEAD") for method, _ in sent), sent

    blocked = {(b["method"], b["url"].replace(site, "")) for b in browser.blocked}
    assert ("POST", "/submit") in blocked  # form.submit() on load
    assert ("POST", "/api/write") in blocked  # fetch POST
    assert ("DELETE", "/api/delete") in blocked  # fetch DELETE
    assert all(method not in ("GET", "HEAD") for method, _ in blocked)

    assert result.error is None
    assert "Visible text before any script runs." in result.text
    assert all(m in ("GET", "HEAD") for counts in browser.request_counts.values() for m in counts)


def test_missing_browser_gives_clear_error_and_leaves_playwright_usable(site, monkeypatch, tmp_path):
    # Regression: a failed launch used to leave Playwright's event loop running, so every
    # later browser failed with "Sync API inside the asyncio loop".
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))  # empty folder: no Chromium
    with pytest.raises(BrowserNotInstalled, match="setup_browser"):
        LockedBrowser().__enter__()
    monkeypatch.undo()
    with LockedBrowser(settle_ms=200) as browser:
        assert browser.render(site + "/about").error is None


def test_each_render_starts_without_cookies(site, httpserver):
    with LockedBrowser(settle_ms=500) as browser:
        browser.render(site + "/set-cookie")
        second = browser.render(site + "/echo-cookie")
    assert second.text.strip() == ""


def test_renders_page_with_strict_content_security_policy(site):
    # Regression: wait_for_function evaluates its predicate inside the page, which a
    # policy without 'unsafe-eval' refuses; the render then failed for the whole audit.
    with LockedBrowser(settle_ms=300) as b:
        rr = b.render(site + "/csp/strict")
    assert rr.error is None, rr.error
    assert "written by script under a strict policy" in rr.text
