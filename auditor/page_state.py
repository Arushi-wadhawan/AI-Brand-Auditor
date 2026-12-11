"""Is this response real content, a refusal, or an error page served with status 200?

Generic signals only: status codes, challenge-page markers, and error phrases near the top of
a short page. An error page must not be read as the site's content, and a site that refuses
our crawler must not look like a site with no problems.
"""

from __future__ import annotations

import re

REFUSED_STATUSES = {401, 403, 407, 429, 451}
ERROR_MAX_WORDS = 120  # error screens are short; an article about errors is not
ERROR_HEAD_WORDS = 40  # the message comes first, before any footer
MIN_WORDS = 5  # fewer words than this is a page that did not load, if it was also cut off
FALLBACK_MIN_WORDS = 50  # the served HTML must hold at least this much to stand in for the rendering
_CHALLENGE_MAX_WORDS = 80

_ERROR = re.compile(
    r"something went wrong|an (?:unexpected )?error (?:has )?occurred|application error"
    r"|(?:page|site) (?:is )?(?:temporarily )?unavailable|service unavailable|internal server error"
    r"|(?:page|content) (?:was |could )?not (?:be )?found|(?:page|content) (?:can(?:no|')t|cannot) be (?:found|loaded|displayed)"
    r"|(?:failed|unable) to load|check your (?:network|internet|connection)|enable javascript to (?:run|use|view|continue)",
    re.I,
)


def word_count(text: str | None) -> int:
    return len((text or "").split())


def error_phrase(text: str | None) -> str | None:
    """The error message a short page opens with, or None if it looks like content."""
    words = (text or "").replace("’", "'").split()
    if not words or len(words) > ERROR_MAX_WORDS:
        return None
    match = _ERROR.search(" ".join(words[:ERROR_HEAD_WORDS]))
    return match.group(0) if match else None


def refusal(status: int | None, headers: dict[str, str], html: str, text: str, error: str | None = None) -> str | None:
    """Why the site did not give our crawler this page, or None if it answered."""
    from auditor.checks.access import CHALLENGE_MARKERS

    if status is None:
        return f"the site could not be reached ({error or 'no response'})"
    if status in REFUSED_STATUSES:
        return f"the site refuses our crawler (HTTP {status})"
    if status >= 500:
        return f"the site answered with a server error (HTTP {status})"
    if "cf-mitigated" in headers:
        return "the site answers our crawler with a bot challenge"
    if word_count(text) <= _CHALLENGE_MAX_WORDS:
        head = (html or "")[:6000].lower()
        # "challenge-platform" is also a script on ordinary Cloudflare pages, so it proves nothing here.
        marker = next((m for m in CHALLENGE_MARKERS if m in head and m != "challenge-platform"), None)
        if marker:
            return f'the site answers our crawler with a bot challenge ("{marker}")'
    return None
