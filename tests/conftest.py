"""Shared fixtures: a local static site served by pytest-httpserver. No test touches the internet.

Two variants of the same site:
- `site`: planted faults, one per Access check (see tests/fixtures/site/*.html and robots.txt)
- `clean_site`: same pages without the faults; every check must find nothing
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from werkzeug import Request, Response

from auditor.safe_client import SafeClient

SITE_DIR = Path(__file__).parent / "fixtures" / "site"
CLEAN_DIR = SITE_DIR / "clean"

CHALLENGE_PAGE = """<!doctype html><html><head><title>Just a moment...</title></head>
<body><p>Checking your browser before accessing the site.</p></body></html>"""


def _site_handler(base: str, clean: bool):
    hits: dict[str, int] = {}

    def handler(request: Request) -> Response:
        path = request.path
        ua = request.headers.get("User-Agent", "")
        hits[path] = hits.get(path, 0) + 1

        # Rate-limit endpoints for the 429 retry tests
        if path == "/rate-limited-once" and hits[path] == 1:
            return Response("slow down", status=429, headers={"Retry-After": "0"})
        if path == "/rate-limited-once":
            return Response("ok", mimetype="text/plain")
        if path == "/always-429":
            return Response("slow down", status=429, headers={"Retry-After": "0"})

        # Special endpoints for client tests
        if path == "/set-cookie":
            resp = Response("cookie set", mimetype="text/plain")
            resp.set_cookie("session", "abc123")
            return resp
        if path == "/echo-cookie":
            return Response(request.headers.get("Cookie", ""), mimetype="text/plain")
        if path == "/echo-ua":
            return Response(ua, mimetype="text/plain")
        if path == "/redirect":
            return Response("", status=302, headers={"Location": "/about"})
        if path == "/redirect-loop":
            return Response("", status=302, headers={"Location": "/redirect-loop"})

        # Planted faults for fetch_as_agent (faulty site only)
        if not clean and "PerplexityBot" in ua:
            return Response("Forbidden", status=403, mimetype="text/html")
        if not clean and "ClaudeBot/" in ua:
            return Response(CHALLENGE_PAGE, status=200, mimetype="text/html")

        file = _file_for(path, clean)
        if file is None:
            return Response("not found", status=404, mimetype="text/html")
        body = file.read_text(encoding="utf-8").replace("{{BASE}}", base)
        mimetype = {".txt": "text/plain", ".xml": "application/xml", ".js": "text/javascript",
                    ".css": "text/css"}.get(file.suffix, "text/html")
        headers = {}
        if not clean and path == "/faq":  # planted fault for robots_meta, in a header
            headers["X-Robots-Tag"] = "googlebot: nosnippet"
        if path.startswith("/csp/"):  # scripts only from this site, and no eval
            headers["Content-Security-Policy"] = "script-src 'self'"
        return Response(body, mimetype=mimetype, headers=headers)

    return handler


def _file_for(path: str, clean: bool) -> Path | None:
    root = CLEAN_DIR if clean else SITE_DIR
    if path == "/" or (path == "/en" and not clean):  # /en serves the home page again, like many locale sites
        file = root / "index.html"
    elif Path(path).suffix:  # robots.txt, sitemap.xml, static/site.js ...
        file = root / path.lstrip("/")
    else:
        file = root / (path.lstrip("/") + ".html")
    if not file.is_file() or (not clean and CLEAN_DIR in file.parents):
        return None
    return file


@pytest.fixture(scope="session")
def httpserver_listen_address():
    # 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and each new
    # connection waits ~2 s for the fallback.
    return ("127.0.0.1", 0)


def _serve(httpserver, clean: bool) -> str:
    base = httpserver.url_for("/").rstrip("/")
    httpserver.expect_request(re.compile(r"^/.*")).respond_with_handler(_site_handler(base, clean))
    return base


@pytest.fixture
def site(httpserver):
    """Base URL of the faulty fixture site, e.g. http://127.0.0.1:PORT (no trailing slash)."""
    return _serve(httpserver, clean=False)


@pytest.fixture
def clean_site(httpserver):
    """Base URL of the clean variant of the fixture site."""
    return _serve(httpserver, clean=True)


@pytest.fixture
def client():
    with SafeClient(min_interval=0) as c:
        yield c


def methods_seen(httpserver) -> list[tuple[str, str]]:
    return [(req.method, req.path) for req, _ in httpserver.log]


def user_agents_seen(httpserver) -> list[tuple[str, str]]:
    return [(req.headers.get("User-Agent", ""), req.path) for req, _ in httpserver.log]


@pytest.fixture(autouse=True)
def no_live_llm(monkeypatch, tmp_path):
    """No test may reach the Groq API: no key, and a cache that starts empty.

    An LLM built without a fake transport then fails with LLMUnavailable on its first call.
    """
    from auditor import config

    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    monkeypatch.setattr(config, "LLM_CACHE_DIR", tmp_path / "llm_cache")
    monkeypatch.setattr(config, "LLM_OFFLINE", False)
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)
