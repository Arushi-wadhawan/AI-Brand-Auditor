"""Settings shared by every stage. Secrets come from .env (see .env.example)."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Playwright's Chromium lives in the project (git-ignored), not in %LOCALAPPDATA%.
# Override with the PLAYWRIGHT_BROWSERS_PATH environment variable.
BROWSERS_DIR = PROJECT_ROOT / ".playwright-browsers"

try:  # optional: .env is only needed from Day 4
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

# Our own crawler identity. The token is what robots.txt groups are matched against.
CRAWLER_TOKEN = "AIVisibilityAudit"
CRAWLER_USER_AGENT = f"{CRAWLER_TOKEN}/0.1 (read-only site audit; sends GET and HEAD only)"

# Crawl size
MAX_PAGES_FULL = 25
MAX_PAGES_DEMO = 10
MAX_CANDIDATE_URLS = 2000
MAX_CHILD_SITEMAPS = 3

# Politeness: at most one page fetch per second per host.
MIN_SECONDS_BETWEEN_PAGES = 1.0

# Limits
HTTP_TIMEOUT_S = 20.0
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 500 * 1024  # RFC 9309 asks parsers to handle at least 500 KiB
BROWSER_NAV_TIMEOUT_MS = 30_000
BROWSER_SETTLE_MS = 5_000  # extra wait for network idle after DOMContentLoaded

# The eight AI user agents the Access checks test (Day 2).
AI_AGENTS = [
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "PerplexityBot",
    "Google-Extended",
    "CCBot",
]

# LLM (Day 4)
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
AUDIT_MODEL = os.getenv("AUDIT_MODEL", "")
LLM_ALLOWED_HOST = "api.groq.com"
