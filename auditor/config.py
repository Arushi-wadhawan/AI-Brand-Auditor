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
MAX_CHILD_SITEMAPS = 10  # stores often split products, pages, collections and blogs into separate files
MAX_LISTED_SITEMAPS = 10  # sitemaps named in robots.txt; international sites list hundreds, one set per country
MAX_SITEMAP_URLS = 20_000

# Politeness: at most one page fetch per second per host.
MIN_SECONDS_BETWEEN_PAGES = 1.0

# Limits
HTTP_TIMEOUT_S = 20.0
RETRY_429_MAX_WAIT_S = 10.0  # on 429, wait Retry-After (default 5 s, capped here) and retry once
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 500 * 1024  # RFC 9309 asks parsers to handle at least 500 KiB
BROWSER_NAV_TIMEOUT_MS = 30_000
BROWSER_SETTLE_MS = 5_000  # extra wait for network idle after DOMContentLoaded

# The eight AI user agents the Access checks test.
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

# What each agent is used for. Blocking a search or user-request agent stops the
# brand being found or quoted in answers (severity 3); blocking a training agent is
# often a deliberate opt-out and only affects what future models learn (severity 2).
AGENT_PURPOSE = {
    "GPTBot": "training",
    "OAI-SearchBot": "search",
    "ChatGPT-User": "user_request",
    "ClaudeBot": "training",
    "Claude-SearchBot": "search",
    "PerplexityBot": "search",
    "Google-Extended": "training",  # also governs Gemini grounding; Google crawls as Googlebot
    "CCBot": "training",
}

# User-agent strings sent by fetch_as_agent. Firewall and CDN rules match the product
# token (e.g. "GPTBot"); the rest follows the style each vendor publishes.
AGENT_USER_AGENTS = {
    "GPTBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.3; +https://openai.com/gptbot)",
    "OAI-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.3; +https://openai.com/searchbot",
    "ChatGPT-User": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot",
    "ClaudeBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)",
    "Claude-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-SearchBot/1.0; +https://www.anthropic.com)",
    "PerplexityBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
    "CCBot": "CCBot/2.0 (https://commoncrawl.org/faq/)",
}
# Tokens that exist only in robots.txt: no crawler sends them as a user agent, so
# fetching as them would test nothing.
ROBOTS_ONLY_TOKENS = {"Google-Extended"}

# Access check thresholds
JS_TEXT_COVERAGE_MIN = 0.30  # spec: finding when raw HTML holds under 30% of rendered text
JS_MIN_RENDERED_WORDS = 50  # pages with less rendered text are too small to judge
MAX_AGENT_KEY_PAGES = 3

# LLM (Day 4). Key and model come from .env; nothing else here is secret.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
# openai/gpt-oss-120b: supports strict json_schema output (constrained decoding).
# Groq free-tier limits for it (console.groq.com/docs/rate-limits, Dec 2026):
# 30 requests/min, 1,000 requests/day, 8,000 tokens/min, 200,000 tokens/day.
# Tokens per minute is the limit a full audit reaches first, so calls are spaced by tokens.
DEFAULT_MODEL = "openai/gpt-oss-120b"
AUDIT_MODEL = os.getenv("AUDIT_MODEL", "") or DEFAULT_MODEL
LLM_ALLOWED_HOST = "api.groq.com"
LLM_BASE_URL = f"https://{LLM_ALLOWED_HOST}"
LLM_REQUESTS_PER_MIN = int(os.getenv("AUDIT_LLM_RPM", "30"))
LLM_TOKENS_PER_MIN = int(os.getenv("AUDIT_LLM_TPM", "8000"))
LLM_MAX_OUTPUT_TOKENS = 2000  # answer plus the model's reasoning
LLM_REASONING_EFFORT = "low"  # gpt-oss reasons before answering; low keeps tokens down
LLM_TIMEOUT_S = 60.0
LLM_RETRIES_ON_429 = 2
LLM_MAX_WAIT_ON_429_S = 65.0  # a longer Retry-After means the daily quota is gone
LLM_CACHE_DIR = Path(os.getenv("AUDIT_LLM_CACHE", str(PROJECT_ROOT / "data" / "cache")))
# 1 = never call the API; a cache miss fails the AI stage instead (tests and CI).
LLM_OFFLINE = os.getenv("AUDIT_LLM_OFFLINE", "") == "1"

# Passages (Day 4)
PASSAGE_MIN_WORDS = 80
PASSAGE_MAX_WORDS = 150
BOILERPLATE_SHARE = 0.5  # a passage on at least half the pages (menus, footers) is kept once

# AI tasks
BRAND_CLARITY_MAX_PASSAGES = 12
BUYER_QUESTIONS_PER_CALL = 4
BUYER_PASSAGES_PER_QUESTION = 3
FACT_WORDS_PER_CALL = 1000  # passage words sent per fact-extraction call
FACT_MAX_CALLS = 6
CLAIM_MAX_PASSAGES = 12
CLAIM_MAX_CLAIMS = 8
CLAIM_PASSAGES_PER_CLAIM = 2
CLAIMS_PER_CALL = 4
