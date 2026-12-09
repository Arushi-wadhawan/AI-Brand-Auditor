# AI Visibility Audit

How easily can AI assistants access, understand and cite a brand's website?
Give it a URL; it returns evidence-backed findings, prioritised recommendations
and a developer handoff. It never changes the site it audits.

See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the design and the seven-day plan.

## Status

Day 3 of 7: read-only HTTP client, locked-down browser, crawler with raw and
rendered text and page types, and all 13 technical checks:

- Access: AI crawlers in robots.txt, fetching as AI agents, JavaScript-only
  content, noindex/nosnippet, sitemap
- Understand: JSON-LD per page type, titles/descriptions/headings, page types
- Cite: price in page text, canonical, author and date, brand entity details

`llms.txt` is recorded for information only. `audit.py` writes `pages.json`,
`findings.json` and `run_log.json`. Any check can be run again on a saved run,
offline, for the whole crawl or one page:

    python audit.py https://example.com --check canonical,jsonld --page https://example.com/about

## Read-only guarantee

The audit sends only GET and HEAD requests to the site it audits.

- `auditor/safe_client.py` is the only module that may import an HTTP library.
  Any other method raises `ReadOnlyViolation` before it is sent.
- `auditor/browser.py` routes every request a page makes; anything that is not
  GET or HEAD is stopped inside the browser and recorded in `run_log.json`.
- No cookies or storage carry over between requests or pages; no forms are filled.
- Our crawler obeys `robots.txt` for its own agent (`AIVisibilityAudit`) and
  fetches at most one page per second per host.

## Setup (Windows, PowerShell)

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m auditor.setup_browser
```

Chromium is installed into the project's `.playwright-browsers/` folder (git-ignored),
not the usual `%LOCALAPPDATA%\ms-playwright`. On Windows, packaged apps can have
their AppData writes redirected, so a browser installed there from one app may be
invisible to another terminal. To use another folder, set `PLAYWRIGHT_BROWSERS_PATH`.

## Run

```powershell
.\.venv\Scripts\python.exe audit.py https://www.example.com --demo
```

Output goes to `runs/<site>/<timestamp>/`: `pages.json`, `run_log.json`, and
`html/` with the raw and rendered HTML of each page.

## Test

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Tests use a local fixture site only; none touch the internet.
