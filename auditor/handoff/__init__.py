"""HANDOFF.md: one section per recommendation, in priority order (plan 5.1, 5.2).

Every section has the spec's five parts, in this order and under these headings:
1. Finding and evidence   2. Confirm it   3. Fix   4. Done when   5. Re-check

Parts 2 and 3 come from templates/<finding_type>.md, filled by fill.py. The rest is built
here. Only the drafts of brand_unclear and buyer_question_unanswered come from the LLM;
both are labelled "Draft: check the facts before publishing".
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from string import Template

from auditor import config, html_text
from auditor.finding_types import FINDING_TYPES
from auditor.handoff.fill import FILLERS, FillContext
from auditor.models import Finding, Page, Recommendation, RunLog
from auditor.recommend import urls_for
from auditor.robots import Robots

TEMPLATES_DIR = Path(__file__).parent / "templates"
PARTS = ("1. Finding and evidence", "2. Confirm it", "3. Fix", "4. Done when", "5. Re-check")
EVIDENCE_SHOWN = 3
URLS_SHOWN = 5
AGREEMENT_FILE = config.PROJECT_ROOT / "evals" / "agreement.json"

HEADER = """\
> **For an AI coding tool (Claude Code, Cursor, ...).** This file comes from a read-only audit of
> how well AI assistants can access, understand and cite {site}. Each section below is one repair, in
> priority order. For each section: run the "Confirm it" command to check the problem still exists,
> find where this codebase produces the page or file named, and propose the change in "Fix" as a diff
> for a developer to review. Do not deploy anything. Anything marked "Draft: check the facts before
> publishing" or containing `REPLACE` needs a person to supply or check the facts; never invent them.
> Skip a section if this codebase does not control what it changes (for example a CDN setting) and
> say so instead.
"""


def load_template(finding_type: str) -> tuple[str, str]:
    """(confirm, fix) parts of a type's template."""
    text = (TEMPLATES_DIR / f"{finding_type}.md").read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->\s*", "", text, flags=re.S)
    m = re.search(r"^## Confirm\s*\n(.*?)^## Fix\s*\n(.*)\Z", text, flags=re.S | re.M)
    if not m:
        raise ValueError(f"template {finding_type}.md needs a '## Confirm' and a '## Fix' section")
    return m.group(1).strip(), m.group(2).strip()


def template_types() -> set[str]:
    return {p.stem for p in TEMPLATES_DIR.glob("*.md")}


def _drafts(ai_outputs: dict | None) -> tuple[dict[str, dict], str]:
    faq, brand = {}, ""
    for t in (ai_outputs or {}).get("tasks", []):
        if t["task"] == "faq_drafts":
            faq = {r["question_id"]: r for r in t.get("results", []) if r.get("question_id")}
        if t["task"] == "brand_clarity" and t.get("replies"):
            brand = t["replies"][0].get("draft_summary", "")
    return faq, brand


def _evidence_line(f: Finding) -> str:
    line = f"- **{f.finding_id}** (severity {f.severity}{', heuristic' if f.heuristic else ''}) {f.url}  \n  {f.evidence}"
    if f.source == "ai":
        line += f"  \n  _{f.model}, prompt {f.prompt_version}" + (f", passage {f.passage_id}" if f.passage_id else "") + "_"
    return line


def _recheck_cmd(start_url: str, target: str, run_dir: Path | None) -> str:
    run = f' --run "{run_dir.as_posix()}"' if run_dir else ""
    return f"python audit.py {start_url} --recheck {target}{run}"


def section(rec: Recommendation, findings: list[Finding], ctx: FillContext, start_url: str,
            run_dir: Path | None) -> str:
    by_id = {f.finding_id: f for f in findings}
    fs = [by_id[i] for i in rec.finding_ids]
    ft = FINDING_TYPES[rec.finding_type]
    urls = urls_for(rec, findings)
    confirm_t, fix_t = load_template(rec.finding_type)
    values = FILLERS[rec.finding_type](rec, fs, ctx)
    confirm = Template(confirm_t).safe_substitute(values)
    fix = Template(fix_t).safe_substitute(values)

    shown = [_evidence_line(f) for f in fs[:EVIDENCE_SHOWN]]
    if len(fs) > EVIDENCE_SHOWN:
        shown.append(f"- and {len(fs) - EVIDENCE_SHOWN} more: "
                     + ", ".join(f.finding_id for f in fs[EVIDENCE_SHOWN:]) + " (evidence in findings.json)")
    url_list = ", ".join(urls[:URLS_SHOWN]) + (f" and {len(urls) - URLS_SHOWN} more" if len(urls) > URLS_SHOWN else "")
    recheck = [_recheck_cmd(start_url, rec.id, run_dir)]
    if len(fs) > 1:
        recheck.append(f"# or one finding at a time, e.g.\n{_recheck_cmd(start_url, fs[0].finding_id, run_dir)}")

    return "\n".join([
        f"## {rec.id} · {rec.title}",
        "",
        f"Priority **{rec.priority:g}** = severity {rec.severity} × reach {rec.reach} ÷ effort {rec.effort} · "
        f"area: {rec.area} · findings: {', '.join(rec.finding_ids)}  ",
        f"Pages: {url_list}",
        "",
        f"### {PARTS[0]}",
        f"**What to change:** {rec.what}  ",
        f"**Why it matters:** {rec.why}",
        "",
        *shown,
        "",
        f"### {PARTS[1]}",
        confirm,
        "",
        f"### {PARTS[2]}",
        fix,
        "",
        f"### {PARTS[3]}",
        f"Done when {ft.done_when}.",
        "",
        f"### {PARTS[4]}",
        "Runs only the check behind these findings again, on the live site (read-only):",
        "```bash",
        *recheck,
        "```",
        "",
    ])


def _agreement() -> dict | None:
    try:
        return json.loads(AGREEMENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def render(recs: list[Recommendation], findings: list[Finding], pages: list[Page], log: RunLog,
           ai_outputs: dict | None = None, run_dir: Path | None = None) -> str:
    from auditor.crawler import origin_of

    origin = origin_of(log.start_url)
    pages_by_url: dict[str, Page] = {}
    for p in pages:
        if p.status == 200:
            pages_by_url.setdefault(html_text.normalise_url(p.final_url).rstrip("/"), p)
            pages_by_url.setdefault(html_text.normalise_url(p.url).rstrip("/"), p)
    home = next((p for p in pages if p.page_type == "home" and p.status == 200), None)
    if home is not None:  # an audit of /in/en/ has no page at the site's root
        pages_by_url.setdefault(html_text.normalise_url(origin + "/").rstrip("/"), home)
    faq, brand = _drafts(ai_outputs)
    ctx = FillContext(origin=origin, pages_by_url=pages_by_url,
                      robots=Robots.from_summary(log.robots) if log.robots else None,
                      faq_drafts=faq, brand_draft=brand)

    site_reqs = sum(n for m in log.site_requests.values() for n in m.values())
    browser_reqs = sum(n for m in log.browser_requests.values() for n in m.values())
    lines = [
        f"# HANDOFF: AI visibility fixes for {origin}",
        "",
        HEADER.format(site=origin),
        f"- **Audit:** {log.started_at[:16].replace('T', ' ')}, {log.mode} mode, "
        f"{sum(1 for p in pages if p.status == 200)} pages read"
        + (f", run folder `{run_dir.as_posix()}`" if run_dir else ""),
        f"- **Read-only:** {site_reqs + browser_reqs} requests to the site, all GET or HEAD: "
        f"{'yes' if log.all_methods_read_only() else 'NO'}. "
        + (f"LLM (separate): {log.llm_model}, {log.llm_calls} API calls, {log.llm_cache_hits} from cache"
           if log.llm_model else "No LLM calls (AI stage not run)"),
        f"- **Findings:** {len(findings)} in {len(recs)} recommendations. Evidence for every finding is in "
        "`findings.json`; commands use `curl` and `grep` (macOS, Linux, WSL or Git Bash).",
    ]
    if log.partial_stages:
        lines.append("- **Partial:** " + "; ".join(log.partial_stages)
                     + ". Findings from these stages may be missing.")
    lines += [f"- **Note:** {n}" for n in log.notes
              if n.startswith(("home page:", "section:", "location:", "error pages:", "rendering:"))]
    agreement = _agreement()
    if agreement:
        rates = [f"{t} {v['rate']:.0%} of {v['labelled']}" for t, v in agreement.get("tasks", agreement).items()
                 if isinstance(v, dict) and v.get("rate") is not None]
        if rates:
            lines.append("- **AI accuracy (agreement with hand labels):** " + ", ".join(rates))
    lines += ["", "| # | Priority | Recommendation | Findings |", "|---|---|---|---|"]
    lines += [f"| {r.id} | {r.priority:g} | {r.title} | {len(r.finding_ids)} |" for r in recs]
    lines.append("")
    if log.crawl_blocked:
        lines.append(f"**Nothing was audited:** {log.crawl_blocked}. This is not a clean result. It also does not show "
                     "that AI assistants are blocked: the site may treat their crawlers differently from ours.")
    elif not recs:
        lines.append("No findings: nothing to change.")
    for rec in recs:
        lines.append(section(rec, findings, ctx, log.start_url, run_dir))
    return "\n".join(lines).rstrip() + "\n"
