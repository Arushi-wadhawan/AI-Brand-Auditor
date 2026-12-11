# AI Visibility Audit — Implementation Plan

Source: *AI Visibility Audit System — Architecture v3 (Lean)*, 6 Dec 2026.
Goal: URL in → evidence-backed findings → prioritised recommendations → `HANDOFF.md`, read-only, ₹0, seven days.

Section 5 records how this plan resolves the places where the spec is ambiguous or contradicts itself. Those decisions are already built into the day-by-day steps.

## 1. Starting point

The project starts fresh in `C:\Users\HP\AI brand Auditor` (own Git repo and `.venv`). The older scaffold in `C:\Users\HP\Brand Auditor` was built for a different design (multi-market product comparison with SQLite, LangGraph agents, FAISS); it is left untouched and nothing is reused from it. Dependencies are only those in `requirements.txt`.

### The sites to audit are not known in advance

The audit must work on any brand website it is given. No site is part of the design, and none is assumed while building.

- **Correctness is proven on the local fixture site** (`tests/fixtures/site/`), where every check has a planted fault and a clean control page. CI uses only this site.
- **Public sites are smoke tests only**: one or two varied sites (e.g. a store, a service business, a content site) run after a day's work to catch crashes and rules that do not generalise. Which sites is not important, and they are not saved as references.
- **No site-specific code**: no hostnames, paths or brand names in rules. When a real site shows a rule is wrong, the fix must be a general pattern, and it gets a fixture or unit test that does not name the site.
- **Day 7** runs the audit on whatever sites are chosen then, sites never used during the build, to show it works on sites it has never seen.

## 2. Target layout

```
audit.py                    CLI: audit.py <url> [--demo] [--recheck <id>] [--run <dir>] [--events <file>]
app.py                      Streamlit walkthrough
config.py                   model ID, limits, user agent, AI agent list (reads .env)
auditor/
  safe_client.py            the only module allowed to import httpx
  browser.py                Playwright wrapper, non-GET/HEAD aborted
  crawler.py                robots, sitemap, link discovery, raw + rendered text
  page_types.py             home / product / category / pricing / faq / blog / about / other
  models.py                 Page, Passage, Finding, Recommendation, RunLog (pydantic)
  finding_types.py          the 15 finding types: area, severity, effort, template (section 4)
  checks/
    access.py               5 checks
    understand.py           3 checks (+ page type, no finding)
    cite.py                 4 checks
    registry.py             check name -> function, used by --recheck
  ai/
    llm.py                  Groq client: host lock, throttle, hash cache, JSON schema, temp 0
    passages.py             split + number passages, BM25 search
    grounding.py            quote verification, drop + count
    normalise.py            entity, variant, unit and currency normalisation
    tasks/                  brand_clarity, buyer_questions, fact_consistency, claim_support
    prompts/                one versioned file per task
  recommend.py              grouping + priority
  handoff/                  templates/<finding_type>.md + HANDOFF.md writer
  pipeline.py               stages as a generator of progress events
  store.py                  runs/<site>/<timestamp>/ read + write
evals/                      labels/*.jsonl, agreement.py
tests/                      fixtures/site/ (planted faults), fixtures/llm_cache/, test_*.py
.github/workflows/ci.yml
```

## 3. Core contracts (settle on Day 1, everything else depends on them)

- **Page**: `url, status, headers, raw_html, raw_text, rendered_text, page_type, page_hash, fetched_at, jsonld[], img_alts[]`.
- **Passage**: `id` (`p-<page#>-<n>`), `url`, `text`.
- **Finding**: exactly the JSON in the spec, plus `finding_type`, `severity`, `effort`, `passage_id`, `heuristic` (bool), `recommendation_id`.
  `finding_id` is `<area>-<nnn>`, unique within a run. `--recheck` looks it up in a saved run, so it does not need to be stable across runs.
- **Recommendation**: `id` (`rec-<nn>`), `finding_type, title, what, why, area, finding_ids[≥1], severity, reach, effort, priority`.
- **RunLog**: per-host request counts by method for the audited site, LLM call count, cache hits, grounding drops per task, skipped agent fetches, `llms.txt` info, partial-stage flags.
- **Run folder**: `pages.json, passages.json, findings.json, recommendations.json, run_log.json, HANDOFF.md`. Use a colon-free timestamp (`2026-12-10T104200`), since Windows rejects `:` in paths.
- **Progress events**: `pipeline.run()` yields `{stage, pages_fetched, findings_raised, message}`. The CLI prints them, or appends them as JSON lines to `--events`; Streamlit reads that file.

## 4. Finding types

Each finding type has one handoff template, a default severity and an effort, which drive the priority. Severity and effort follow the spec's 1–3 scales; reach is computed per recommendation (section 5.1). Templates marked **full** are the eight the spec names: they carry a paste-ready fix. **Short** templates give the confirm command, the change in words, and the done-when condition.

| # | Finding type | Raised by | Area | Sev | Effort | Template | Done when |
|---|---|---|---|---|---|---|---|
| 1 | `ai_crawler_blocked` | `robots_ai_agents` | access | 3 | 1 | full: `robots.txt` lines | the agent is allowed on public paths |
| 2 | `bot_challenge` | `fetch_as_agent` | access | 3 | 1 | full: CDN/WAF rule to allow verified AI bots | the agent's fetch returns 200 with page text |
| 3 | `js_only_content` | `js_dependency` | access | 3 | 3 | full: server-render or pre-render steps | raw HTML holds ≥ 30% of rendered text |
| 4 | `noindex_key_page` | `robots_meta` | access | 3 | 1 | full: meta/header to remove | no `noindex`/`nosnippet` on the page |
| 5 | `sitemap_gap` | `sitemap` | access | 2 | 1 | short | sitemap exists and lists the key pages |
| 6 | `structured_data_missing` | `jsonld` | understand | 2 | 3 | full: JSON-LD block built from page facts | the required type parses with required properties |
| 7 | `meta_heading_issue` | `meta_headings` | understand | 1 | 2 | short | one title, one description, one H1, ordered headings |
| 8 | `no_price_in_text` | `facts_in_text` + `facts_numeric` | cite | 2 | 2 | full: where to put the price and spec in HTML text | a price regex matches the page text (specs are recorded, not required) |
| 9 | `canonical_issue` | `canonical` | cite | 2 | 1 | short | one canonical, pointing to itself or to a working page of the same site |
| 10 | `author_date_missing` | `author_date` | cite | 1 | 2 | short | author or organisation and a date in text or JSON-LD |
| 11 | `entity_details_missing` | `entity_details` | cite | 2 | 2 | short | name, address, `sameAs` links present |
| 12 | `brand_unclear` | brand clarity | understand | 3 | 2 | short, with LLM draft of a 2-sentence summary | the task can state what, to whom, where |
| 13 | `buyer_question_unanswered` | buyer questions | understand | 2 | 2 | full: LLM draft FAQ answer | the question is answered by a quoted passage |
| 14 | `fact_inconsistent` | fact consistency | cite | 2 | 2 | short, lists both quotes | both pages state the same value |
| 15 | `claim_unsupported` | claim support | cite | 2 | 2 | full: what evidence to add next to the claim | a supporting passage exists on the site |

The 12 finding-raising checks plus 4 AI tasks map to 15 types because `facts_in_text` and `facts_numeric` share type 8 (section 5.4). `page_type` raises nothing, and `llms.txt` is information only.

## 5. Decisions on spec gaps

### 5.1 Handoff unit: one section per recommendation
The spec says one `HANDOFF.md` section per finding, but its completeness test and its grouping rule ("add Product structured data to 12 pages" once) work per recommendation.

- One section per recommendation, in priority order. The header lists every finding ID it covers and the affected URLs; evidence is shown for up to three, the rest linked to `findings.json`.
- Grouping key: `finding_type`, plus `page_type` for types 6, 8 and 10, so "Product JSON-LD on product pages" and "Organization JSON-LD on home" stay separate repairs. Type 7 (titles and headings) is one group: its fix is the same on every page type, and splitting it gave five near-identical low-priority items. Types 1 and 2 also split by what the agent is for (answer agents vs training agents: unblocking training crawlers is a business decision), and type 13 by verified vs unverified (an unverified question asks someone to check a page the crawl missed).
- Reach: 3 if the type is site-wide (1, 2/3/4 on the home page, 5, 11, 12, verified 13) or covers ≥ 50% of crawled pages; 2 if it covers more than one page of a key page type (home, product, category, pricing, about, faq); else 1. Types 11 (entity details) and verified 13 (a question the site does not answer) are about the brand as a whole, whichever URL the finding is filed under. Severity of a group is the maximum of its findings.
- `--recheck` accepts a finding ID (re-runs that check on that URL) or a recommendation ID (re-runs it on all its URLs). It reads the latest run for the site unless `--run` names one (the handoff's commands always name it, since finding IDs are per run), and prints fixed / still present / not checked per finding, appending them to `rechecks.jsonl`. It fetches robots.txt again, the sitemap for sitemap findings, and the pages the findings are about (for AI findings also the pages they read and an unverified question's likely pages), plus any `--page` URLs; other pages come from the saved run. AI rechecks go through the cache rather than bypassing it: an unchanged page is the same input and gets the same verdict at no quota, a changed page is a new input.
- Tests: every recommendation has exactly one section; every finding appears in exactly one section; each section has all five parts.

### 5.2 Templates: full for the spec's eight, short for the other seven
The spec lists eight templates; section 4 has fifteen types. Every type gets a file in `handoff/templates/`. A test fails the build if a type in `finding_types.py` has no template, or a template has no type. The LLM fills only the draft slots of types 12 and 13, prefixed "Draft: check the facts before publishing". Type 12's draft is brand clarity's `draft_summary`; type 13's drafts come from one `faq_drafts` call after buyer questions (verified gaps only, max 12). Drafts cannot be quote-checked (the site lacks the answer), so the prompt requires `[placeholders]` for any fact the passages do not state, and every figure in a draft that no shown passage contains is listed beside it.

### 5.3 Agent fetches respect robots and compare against a baseline
- Key pages for this check: home, the first product or pricing page, and about or contact; at most 3.
- For each of the 8 agents, fetch a key page as that agent only if `robots.txt` allows that agent on that path. Disallowed pairs are skipped and logged; the block is already a type-1 finding. At most 24 requests, still 1 per second.
- Raise `bot_challenge` only when our own user agent got 200 with page text and the AI agent got 403/429/503, a `cf-mitigated` header, or a page whose text matches challenge markers ("Just a moment", "Attention Required", "captcha", "verify you are human"). If our own agent is also blocked, log it as a crawl limitation, not a finding.
- The report states this detects user-agent rules only; real AI crawlers are often allowed or blocked by verified IP, which this audit cannot test.

### 5.4 "Facts only in an image": merged into `no_price_in_text`, marked heuristic
Code cannot read images, and the spec's "facts in text" and "numbers and units" checks would otherwise raise two findings for one problem. On product and pricing pages:

- Run a price/spec regex over rendered text (₹, Rs, INR, $, €, £ with numbers; numbers with ml, l, g, kg, cm, mm, inch, GB, W, kWh and similar).
- No match, but a price exists in JSON-LD `Offer.price`, `og:price`/`product:price` meta, or image alt text / file names → `no_price_in_text` with `observed.price_found_in` naming where, and `heuristic: true` when the source is an image.
- No match anywhere → the same type with `observed.price_found_in: null`.
- Product name and service lists are covered by `brand_clarity` and `buyer_questions`, not by this check.

### 5.5 Read-only scope: the audited site only
- The guarantee reads: "the audit sends only GET and HEAD requests to the site it audits".
- `safe_client.py` is the only route to the site; `browser.py` aborts non-GET/HEAD inside Playwright.
- `llm.py` is the only route to the LLM. It builds the Groq client with a fixed base URL and refuses to start if the host is not `api.groq.com`.
- `run_log.json` and the report list the two request counts separately: site requests by method (all GET/HEAD) and LLM calls.
- Tests: the POST and form-submit tests from the spec, plus an import test: `httpx`, `requests`, `urllib.request` and `aiohttp` only in `safe_client.py`; `groq` only in `llm.py`.

### 5.6 Determinism comes from the cache
Temperature 0 makes repeats likely, not certain. Re-runs of a site give the same AI results because of the cache.

- Cache key: `sha256(model_id + prompt_version + schema_version + input_text)`; stored in `data/cache/` (git-ignored).
- Changing a prompt means bumping its version, which invalidates only that task.
- CI needs no committed LLM cache: every AI test uses a scripted fake model, conftest blanks `GROQ_API_KEY`, and the workflow sets it empty, so a test that reached for the live API would fail instead of spending quota.
- The README says this in one line.

### 5.7 Fact consistency compares like with like
- The LLM extracts `{entity, variant, attribute, value, unit, quote, passage_id}` per page; `variant` is size, colour, plan or `null`. Each fact must pass quote verification.
- `normalise.py`: entity lower-cased with brand name and punctuation stripped; units converted (ml↔l, g↔kg, cm↔mm↔inch); currency symbols and Rs/INR unified; prices compared without tax wording.
- Flag only when two facts share entity, variant (both `null` counts as a match) and attribute, and differ: numbers by more than 1%, text after normalisation.
- Extract from passages that contain a number, product and pricing pages first, about 1,000 words per call and at most 6 calls. Each fact's value must appear in its quote. Only facts from different pages are compared, so a sale price next to the original price is not a conflict. Text values (country of origin, material) conflict only when they share no words.

### 5.8 LLM model and quota are configuration, with graceful degradation
- `AUDIT_MODEL` and `GROQ_API_KEY` in `.env`. On Day 4, pick a model in the Groq console that supports JSON mode and note its request and token limits in `config.py`.
- Call budget per full audit: brand clarity 1, buyer questions ≤ 7, fact extraction ≈ 10 (batched), claim support 2, drafts ≤ 8 → about 28; demo mode about 15. Within the spec's ~45.
- The client spaces calls to stay under the per-minute limit and, on 429, waits for `retry-after` up to twice.
- If the quota runs out mid-run, the AI stage is marked partial in `run_log.json` and the report; technical findings and the handoff are still produced.

## 6. Day-by-day

### Day 1 — Repo, read-only core, crawler
1. Clean the repo as in section 1; `requirements.txt`; `playwright install chromium`; `.env.example` with `GROQ_API_KEY` and `AUDIT_MODEL`.
2. `models.py` and `finding_types.py` (section 3 and 4) first.
3. `safe_client.py`: wrapper over `httpx.Client` exposing only `get()` and `head()`; a generic `request()` raises `ReadOnlyViolation` for any other method before sending. Redirects followed as GET only. No cookie persistence (fresh jar per request), own user agent, 1 request/second limiter per host, request counter by method.
4. `browser.py`: new context per page (no stored cookies), `service_workers="block"`, `context.route("**/*")` aborts anything not GET/HEAD and counts it, WebSockets closed on open.
5. `crawler.py`: fetch `robots.txt` → obey it for our agent → `sitemap.xml` + home-page links → choose up to 25 (10 in demo) same-host pages, at least one of each page type found → raw fetch + rendered fetch → `Page` objects.
   - Added after real runs: the home page is fetched before the sitemaps, and a site that refuses us stops the crawl with "not audited", never "no findings". At most 10 sitemaps from `robots.txt` are read. A start URL in a country or language section (`/in/en/`) keeps the crawl there. A home page that redirects to a city or region is reported, and a location read from it is unverified. Error screens served with status 200 are left out, or replaced by the HTML as served if that holds the content.
6. `page_types.py`: rules on URL path, JSON-LD `@type`, and headings; unknown → `other`.
7. Tests (section 5.5): POST refused; auto-submitting form blocked in the browser; import test.

**Done when:** one real site crawled to `pages.json`; the read-only tests pass.

### Day 2 — Five Access checks
1. Build `tests/fixtures/site/`: a small static site served by `pytest-httpserver`, with one planted fault per check and a clean control page for each. Include a robots-blocked agent, a challenge page served only to a GPTBot user agent, and a JS-only page.
2. `robots_ai_agents` (8 agents, `urllib.robotparser` on the text fetched through `safe_client`), `fetch_as_agent` (section 5.3), `js_dependency` (raw text < 30% of rendered), `robots_meta` (`noindex`, `nosnippet`, `X-Robots-Tag`), `sitemap`.
3. `llms.txt` recorded as info in `run_log.json`, never a finding.

**Done when:** every planted fault is caught, every control page is clean, and no agent fetch is made on a robots-disallowed path.

### Day 3 — Understand and Cite checks
1. Understand: `jsonld` (required types per page type, JSON parses, required properties present), `meta_headings`, `facts_in_text`.
2. Cite: `canonical`, `facts_numeric`, `author_date`, `entity_details`. `facts_in_text` and `facts_numeric` share one implementation and type 8 (section 5.4).
3. Extend the fixture site with planted faults for all of them, including a price only in an image alt and a price in JSON-LD only.
4. `registry.py` so any check can be run alone on one URL.

**Done when:** all 13 checks run on one real site and write `findings.json`.

### Day 4 — Passages, grounding, first two AI tasks
1. Choose the Groq model (section 5.8) and record its limits.
2. `passages.py`: split rendered text on block boundaries into ~80–150 word passages with IDs; BM25 index.
3. `llm.py`: host lock, temperature 0, JSON mode, pydantic validation with one retry on invalid JSON, throttle and `retry-after` handling, cache (section 5.6).
4. `grounding.py`: normalise whitespace and Unicode quotes on both sides, then require the quote to be a substring of the named passage. Failures are dropped and counted per task in `run_log.json`.
5. `brand_clarity` (1 call), `buyer_questions` (12 questions picked by the business kind brand clarity reports; site-wide BM25, top 3 passages per question; 4 questions per call, so at most 3 calls).
6. Tests: a fabricated quote is dropped and counted; a wrong passage ID is dropped; a cache hit makes no API call; a quota error marks the AI stage partial without failing the run.

**Done when:** ungrounded findings are dropped and counted on a real run.

### Day 5 — Remaining AI tasks and hand-labelling
1. `fact_consistency` with `normalise.py` (section 5.7). Tests: 50 ml vs 200 ml of one product is not flagged; ₹499 vs Rs. 499 is not flagged; ₹499 vs ₹549 for the same variant is.
2. `claim_support`: LLM lists claims with quotes; a second batched call looks for support in BM25-retrieved passages.
3. `evals/`: export 20 outputs per task to JSONL, label by hand (correct / incorrect), `agreement.py` writes the rate per task into `evals/agreement.json`, which the report displays. Budget about three hours for the 80 labels.

**Done when:** an agreement rate is recorded for each task.

### Day 6 — Recommendations, handoff, recheck, CI
1. `recommend.py`: grouping, reach and priority as in section 5.1; ties broken by severity, then finding count.
2. `handoff/`: 15 templates (section 4); file starts with the instruction header for AI coding tools.
3. `--recheck` for finding and recommendation IDs (section 5.1).
4. Tests: the handoff tests from 5.1, the template-coverage test from 5.2, and "every recommendation has ≥ 1 finding with evidence".
5. GitHub Actions: install, `playwright install --with-deps chromium`, `pytest`, with no network beyond the fixture server.

**Done when:** report and handoff build from a saved run; CI is green.

### Day 7 — Walkthrough, unseen sites, README, video
1. `app.py`: URL + mode → progress row per stage → overview with counts by area → recommendation → finding → evidence (URL, snippet, raw vs rendered, passage and prompt version) → downloads. Show both request counts and any partial-stage warning. Sidebar lists saved runs and opens them without network.
2. Run the audit as a **subprocess** (`audit.py <url> --events <file>`) and have Streamlit read the events file. Playwright's sync API inside Streamlit's script thread is unreliable on Windows; this avoids it and reuses the CLI.
3. Audit three sites never used during the build (chosen on the day, of different kinds); fix only crashes, and record false positives honestly in the README.
4. README (what it does, the read-only guarantee as worded in 5.5, how to run, agreement rates, the limits from 5.3, 5.4 and 5.6) and the 90-second video.
5. Save a good run of each site audited on the day as the interview backup.

**Done when:** URL-to-handoff works live on the laptop, and a saved run opens offline.

## 7. Risks and cut order

| Risk | Mitigation |
|---|---|
| Groq quota or Wi-Fi fails in the interview | Cache + saved runs; AI stage degrades to partial (5.8); rehearse the offline path |
| Site blocks our crawler outright | Report it as a crawl limitation with evidence; agent checks still run on `robots.txt` |
| Full run is slow at 1 request/second (25 raw + 25 rendered + ≤ 24 agent fetches ≈ 2 min of waiting alone) | Demo mode of 10 pages; rendered sub-requests are not rate-limited but are counted |
| Page-type rules misclassify on unseen sites | Rules use JSON-LD, Open Graph, URL and heading signals, not site knowledge; fall back to `other`, which runs only the universal checks |
| Rules quietly tuned to the smoke-test sites | Section 1 rule: general patterns only, each with a test that names no site |
| Day slips | Cut claim support, then fact consistency. Never cut read-only tests, quote verification or the evidence view |

## 8. Before starting

- Create a Groq API key and put it in `.env` (already git-ignored).
- No sites need choosing in advance (section 1).
