"""Shared fixtures: a local static site served by pytest-httpserver. No test touches the internet."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from werkzeug import Request, Response

from auditor.safe_client import SafeClient

SITE_DIR = Path(__file__).parent / "fixtures" / "site"


def _site_handler(base: str):
    def handler(request: Request) -> Response:
        path = request.path
        # Special endpoints for client tests
        if path == "/set-cookie":
            resp = Response("cookie set", mimetype="text/plain")
            resp.set_cookie("session", "abc123")
            return resp
        if path == "/echo-cookie":
            return Response(request.headers.get("Cookie", ""), mimetype="text/plain")
        if path == "/echo-ua":
            return Response(request.headers.get("User-Agent", ""), mimetype="text/plain")
        if path == "/redirect":
            return Response("", status=302, headers={"Location": "/about"})
        if path == "/redirect-loop":
            return Response("", status=302, headers={"Location": "/redirect-loop"})

        if path in ("/", "/en"):  # /en serves the home page again, like many locale sites
            file = SITE_DIR / "index.html"
        elif path in ("/robots.txt", "/sitemap.xml"):
            file = SITE_DIR / path.lstrip("/")
        else:
            file = SITE_DIR / (path.lstrip("/") + ".html")
        if not file.is_file():
            return Response("not found", status=404, mimetype="text/html")
        body = file.read_text(encoding="utf-8").replace("{{BASE}}", base)
        mimetype = {".txt": "text/plain", ".xml": "application/xml"}.get(file.suffix, "text/html")
        return Response(body, mimetype=mimetype)

    return handler


@pytest.fixture(scope="session")
def httpserver_listen_address():
    # 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and each new
    # connection waits ~2 s for the fallback.
    return ("127.0.0.1", 0)


@pytest.fixture
def site(httpserver):
    """Base URL of the fixture site, e.g. http://localhost:PORT (no trailing slash)."""
    base = httpserver.url_for("/").rstrip("/")
    httpserver.expect_request(re.compile(r"^/.*")).respond_with_handler(_site_handler(base))
    return base


@pytest.fixture
def client():
    with SafeClient(min_interval=0) as c:
        yield c


def methods_seen(httpserver) -> list[tuple[str, str]]:
    return [(req.method, req.path) for req, _ in httpserver.log]
