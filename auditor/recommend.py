"""Findings -> prioritised recommendations (plan section 5.1; spec "Priority").

One recommendation is one repair. Findings are grouped by finding type, and further by:
- page type, for the types whose fix differs per page type (Product JSON-LD on product
  pages is a different repair from Organization JSON-LD on the home page);
- what the agent is for, for robots.txt and firewall blocks (answer agents vs training
  agents: unblocking training agents is a business decision, unblocking search agents
  almost never is);
- verified or not, for unanswered buyer questions (an unverified one asks someone to
  check a page the crawl did not read, a different job from writing an answer).

    priority = severity x reach / effort          each scored 1-3

severity: the highest of the group's findings. effort: from the finding type.
reach: 3 site-wide, 2 more than one page of a key page type, 1 otherwise (see reach()).
Ties are broken by severity, then by the number of findings.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from auditor import html_text
from auditor.finding_types import FINDING_TYPES
from auditor.models import Finding, Page, Recommendation

# Types whose repair depends on the page type (plan 5.1: types 6-8 and 10).
# meta_heading_issue is left out on purpose: its fix (one title, description and H1, headings in
# order) is the same on every page type, so one recommendation lists them all.
BY_PAGE_TYPE = {"structured_data_missing", "no_price_in_text", "author_date_missing"}

# Types that are about the whole site whichever URL the finding names.
SITE_WIDE = {"ai_crawler_blocked", "sitemap_gap", "brand_unclear", "entity_details_missing"}
# Site-wide when they hit the home page.
SITE_WIDE_ON_HOME = {"bot_challenge", "noindex_key_page", "js_only_content"}
# A buyer question nobody can answer from the site affects every visit an assistant makes:
# the gap is site-wide, not a property of the page the finding is filed under.
SITE_WIDE_VERIFIED = {"buyer_question_unanswered"}

KEY_PAGE_TYPES = {"home", "product", "category", "pricing", "about", "faq"}
SITE_SHARE = 0.5  # covering at least half the crawled pages counts as site-wide

PURPOSE_CLASS = {"search": "answer", "user_request": "answer", "training": "training"}


def _norm(url: str) -> str:
    return html_text.normalise_url(url).rstrip("/")


def affected_urls(f: Finding) -> list[str]:
    """The pages a finding is about. Robots and agent findings name several."""
    urls: list[str] = []
    if f.check == "robots_ai_agents":
        urls = list(f.observed.get("blocked_urls") or [])
    elif f.check == "fetch_as_agent":
        urls = [p["url"] for p in f.observed.get("pages", []) if p.get("url")]
    elif f.check == "fact_consistency":
        urls = [v["url"] for v in f.observed.get("values", []) if v.get("url")]
    elif f.check == "sitemap":
        urls = list(f.observed.get("missing") or [])
    return list(dict.fromkeys(urls or [f.url]))


def page_type_of(f: Finding, pages_by_url: dict[str, Page]) -> str:
    if f.observed.get("page_type"):
        return f.observed["page_type"]
    page = pages_by_url.get(_norm(f.url))
    return page.page_type if page else "other"


def group_key(f: Finding, pages_by_url: dict[str, Page]) -> tuple[str, str]:
    t = f.finding_type
    if t in BY_PAGE_TYPE:
        return t, page_type_of(f, pages_by_url)
    if t in ("ai_crawler_blocked", "bot_challenge"):
        return t, PURPOSE_CLASS.get(f.observed.get("purpose", ""), "answer")
    if t == "buyer_question_unanswered":
        return t, "verified" if f.observed.get("verified", True) else "unverified"
    return t, ""


@dataclass
class Group:
    key: tuple[str, str]
    findings: list[Finding] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    @property
    def finding_type(self) -> str:
        return self.key[0]

    @property
    def qualifier(self) -> str:
        return self.key[1]


def reach(group: Group, pages_by_url: dict[str, Page], crawled: int) -> int:
    t = group.finding_type
    if t in SITE_WIDE:
        return 3
    if t in SITE_WIDE_VERIFIED and group.qualifier == "verified":
        return 3
    types = [pages_by_url[_norm(u)].page_type for u in group.urls if _norm(u) in pages_by_url]
    if t in SITE_WIDE_ON_HOME and "home" in types:
        return 3
    if crawled and len({_norm(u) for u in group.urls if _norm(u) in pages_by_url}) / crawled >= SITE_SHARE:
        return 3
    if any(n > 1 for pt, n in Counter(types).items() if pt in KEY_PAGE_TYPES):
        return 2
    return 1


def _path(url: str) -> str:
    return urlsplit(url).path or "/"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def _agents(group: Group) -> str:
    names = list(dict.fromkeys(f.observed.get("agent", "") for f in group.findings if f.observed.get("agent")))
    return ", ".join(names)


def describe(group: Group) -> tuple[str, str, str]:
    """(title, what to change, why it matters) for one group."""
    t, q, fs = group.finding_type, group.qualifier, group.findings
    n_pages = len(group.urls)
    pt = q or "page"
    if t == "ai_crawler_blocked":
        agents = _agents(group)
        if q == "training":
            return (f"Decide whether to allow AI training crawlers ({agents}) in robots.txt",
                    f"robots.txt blocks {agents}. If the block is not a deliberate opt-out, change their rules "
                    "to allow public pages.",
                    "Training crawlers decide what future models know about the brand. Blocking them is often "
                    "deliberate; it does not stop assistants citing the site in live answers.")
        return (f"Allow AI search agents ({agents}) in robots.txt",
                f"robots.txt blocks {agents} from public pages. Allow them on public paths, keep private ones "
                "(cart, checkout, account) disallowed.",
                "These agents fetch pages when an assistant answers a question. Blocked, the site cannot be "
                "quoted or linked in those answers.")
    if t == "bot_challenge":
        agents = _agents(group)
        return (f"Stop the firewall or CDN blocking {agents}",
                f"Key pages answer {agents} with an error or a challenge page while ordinary visitors get the "
                "page. Allow verified AI agents in the firewall or CDN bot rules.",
                "robots.txt may allow an agent, but if the firewall blocks it the agent still gets no text, so "
                "the brand cannot be read or cited.")
    if t == "js_only_content":
        return (f"Put the main text in the HTML the server sends ({_plural(n_pages, 'page')})",
                "Server-render or pre-render these pages so their text is in the HTML before JavaScript runs.",
                "Most AI crawlers do not run JavaScript. Text that only appears after scripts run is invisible "
                "to them.")
    if t == "noindex_key_page":
        return (f"Remove noindex / nosnippet from {_plural(n_pages, 'key page')}",
                "Remove the noindex or nosnippet directive from these pages' meta tags or X-Robots-Tag header.",
                "noindex keeps a page out of search indexes that assistants draw on; nosnippet forbids quoting "
                "it. Either way the page cannot be cited.")
    if t == "sitemap_gap":
        problem = fs[0].observed.get("problem", "")
        if problem in ("missing", "not_found", "no_sitemap"):
            return ("Publish a sitemap.xml",
                    "Serve /sitemap.xml listing the site's public pages and reference it from robots.txt.",
                    "Crawlers use the sitemap to find pages that are not linked from the home page.")
        return ("Add the missing key pages to the sitemap",
                f"{_plural(n_pages, 'crawled page')} are not in the sitemap. Add them, or fix the URLs the "
                "sitemap lists.",
                "Pages missing from the sitemap are found later, or not at all, by crawlers that rely on it.")
    if t == "structured_data_missing":
        label = next((f.observed.get("required_type") for f in fs if f.observed.get("required_type")), None)
        if label:
            return (f"Add complete {label} JSON-LD to {_plural(n_pages, pt + ' page')}",
                    f"Add {_a(label)} JSON-LD block, in the HTML the server sends, with its required properties.",
                    "Structured data states facts (who the brand is, what a product costs, who wrote an article) "
                    "in a form machines read without guessing.")
        return (f"Fix the JSON-LD that does not parse on {_plural(n_pages, pt + ' page')}",
                "Correct the JSON-LD blocks that fail to parse.",
                "A block that does not parse is ignored, with every fact in it.")
    if t == "meta_heading_issue":
        return (f"Fix titles, descriptions and headings on {_plural(n_pages, 'page')}",
                "Give each page one title, one meta description and one H1, with headings in order.",
                "Titles and headings are how a crawler tells what a page is about and which part answers what.")
    if t == "no_price_in_text":
        return (f"Show the price in the page text on {_plural(n_pages, pt + ' page')}",
                "Put the price, with its currency, in the HTML text near the product name.",
                "Assistants quote prices from page text. A price only in an image, a script or structured data "
                "is easy to miss or misread.")
    if t == "canonical_issue":
        return (f"Fix the canonical URL on {_plural(n_pages, 'page')}",
                "Give each page one canonical link that points to itself or to a working page of the same site.",
                "A wrong canonical tells crawlers to index another URL instead, so this page is not cited.")
    if t == "author_date_missing":
        return (f"Show an author and a date on {_plural(n_pages, pt + ' page')}",
                "Add a visible byline (author or organisation) and a published or updated date.",
                "Assistants prefer sources whose author and date they can state.")
    if t == "entity_details_missing":
        missing = sorted({m for f in fs for m in f.observed.get("missing", [])})
        return ("Complete the brand's entity details" + (f" ({', '.join(missing)})" if missing else ""),
                "State the brand name, address and official social profiles, in text and in Organization "
                "JSON-LD (sameAs).",
                "These details let an assistant tell this brand from others with similar names and link its "
                "profiles.")
    if t == "brand_unclear":
        missing = sorted({m for f in fs for m in f.observed.get("missing", [])})
        words = {"what": "what it offers", "who_for": "who it is for", "where": "where it operates"}
        parts = ", ".join(words.get(m, m) for m in missing) or "what, for whom and where"
        return (f"Say plainly {parts}",
                f"Add one or two sentences to the home and about pages stating {parts}.",
                "An assistant describing the brand repeats what the site states. If the site does not say it, "
                "the assistant guesses or leaves it out.")
    if t == "buyer_question_unanswered":
        if q == "unverified":
            n = len(fs)
            return (f"Check whether {_plural(n, 'buyer question')} {'is' if n == 1 else 'are'} answered on pages "
                    "the audit did not read",
                    "Open the likely pages named below. If they answer the question, link them from the home "
                    "page or footer and list them in the sitemap; if not, add the answer.",
                    "The answer may exist on a page crawlers reach rarely. A page that is hard to find is "
                    "seldom quoted.")
        return (f"Answer {_plural(len(fs), 'buyer question')} on the site",
                "Add the answers, as text on the relevant page or in an FAQ, using the drafts below after "
                "checking the facts.",
                "Assistants answer buyers' questions from the site's own text. An unanswered question gets "
                "a guess, a competitor's answer, or no answer.")
    if t == "fact_inconsistent":
        return (f"Make {_plural(len(fs), 'conflicting fact')} agree across pages",
                "Correct the pages so each fact has one value everywhere.",
                "When pages disagree, an assistant may quote the wrong value or trust neither.")
    if t == "claim_unsupported":
        return (f"Back up {_plural(len(fs), 'marketing claim')} with evidence on the site",
                "Next to each claim, add its source: the study, figure, award or certificate behind it, or "
                "soften the claim.",
                "Assistants are cautious about repeating claims that have no visible support.")
    raise KeyError(f"no description for finding type {t}")


def build(findings: list[Finding], pages: list[Page]) -> list[Recommendation]:
    """Group findings into recommendations, rank them, and set each finding's recommendation_id."""
    pages_by_url: dict[str, Page] = {}
    for p in pages:
        if p.status == 200:
            pages_by_url.setdefault(_norm(p.final_url), p)
            pages_by_url.setdefault(_norm(p.url), p)
    crawled = len({id(p) for p in pages_by_url.values()})

    groups: dict[tuple[str, str], Group] = {}
    for f in findings:
        g = groups.setdefault(group_key(f, pages_by_url), Group(group_key(f, pages_by_url)))
        g.findings.append(f)
        for u in affected_urls(f):
            if u not in g.urls:
                g.urls.append(u)

    recs: list[tuple[Recommendation, Group]] = []
    for g in groups.values():
        ft = FINDING_TYPES[g.finding_type]
        sev = max(f.severity for f in g.findings)
        eff = max(f.effort for f in g.findings)
        rch = reach(g, pages_by_url, crawled)
        title, what, why = describe(g)
        recs.append((Recommendation(
            id="", finding_type=g.finding_type, title=title, what=what, why=why, area=ft.area,
            finding_ids=[f.finding_id for f in g.findings], severity=sev, reach=rch, effort=eff,
            priority=round(sev * rch / eff, 2),
        ), g))

    recs.sort(key=lambda rg: (-rg[0].priority, -rg[0].severity, -len(rg[0].finding_ids), rg[0].finding_ids[0]))
    width = max(2, len(str(len(recs))))
    out = []
    for n, (rec, g) in enumerate(recs, start=1):
        rec.id = f"rec-{n:0{width}d}"
        for f in g.findings:
            f.recommendation_id = rec.id
        out.append(rec)
    return out


def urls_for(rec: Recommendation, findings: list[Finding]) -> list[str]:
    by_id = {f.finding_id: f for f in findings}
    urls: list[str] = []
    for fid in rec.finding_ids:
        for u in affected_urls(by_id[fid]):
            if u not in urls:
                urls.append(u)
    return urls
