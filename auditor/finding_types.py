"""The 15 finding types (plan section 4). Severity and effort drive priority; reach is computed later."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FindingType:
    name: str
    raised_by: tuple[str, ...]  # check names or AI task names
    area: Literal["access", "understand", "cite"]
    severity: int  # 3 stops AI reaching/describing the brand, 2 weakens, 1 minor
    effort: int  # 1 config change, 2 content edit, 3 developer work
    template: Literal["full", "short"]
    source: Literal["technical", "ai"]
    done_when: str


_TYPES = [
    FindingType("ai_crawler_blocked", ("robots_ai_agents",), "access", 3, 1, "full", "technical",
                "robots.txt allows the agent on public paths"),
    FindingType("bot_challenge", ("fetch_as_agent",), "access", 3, 1, "full", "technical",
                "a fetch as the agent returns 200 with page text"),
    FindingType("js_only_content", ("js_dependency",), "access", 3, 3, "full", "technical",
                "raw HTML holds at least 30% of the rendered text"),
    FindingType("noindex_key_page", ("robots_meta",), "access", 3, 1, "full", "technical",
                "no noindex or nosnippet on the page, in meta or X-Robots-Tag"),
    FindingType("sitemap_gap", ("sitemap",), "access", 2, 1, "short", "technical",
                "sitemap.xml exists and lists the key pages"),
    FindingType("structured_data_missing", ("jsonld",), "understand", 2, 3, "full", "technical",
                "the required JSON-LD type parses and has its required properties"),
    FindingType("meta_heading_issue", ("meta_headings",), "understand", 1, 2, "short", "technical",
                "one title, one meta description, one H1, headings in order"),
    FindingType("no_price_in_text", ("facts_in_text", "facts_numeric"), "cite", 2, 2, "full", "technical",
                "the price appears in the page text, not only in structured data or an image"),
    FindingType("canonical_issue", ("canonical",), "cite", 2, 1, "short", "technical",
                "one canonical URL, pointing to the page itself or to a working page of the same site"),
    FindingType("author_date_missing", ("author_date",), "cite", 1, 2, "short", "technical",
                "an author or organisation and an updated date appear in text or JSON-LD"),
    FindingType("entity_details_missing", ("entity_details",), "cite", 2, 2, "short", "technical",
                "brand name, address and sameAs social links are present"),
    FindingType("brand_unclear", ("brand_clarity",), "understand", 3, 2, "short", "ai",
                "the site states what the brand sells, to whom and where"),
    FindingType("buyer_question_unanswered", ("buyer_questions",), "understand", 2, 2, "full", "ai",
                "the question is answered by a quoted passage on the site"),
    FindingType("fact_inconsistent", ("fact_consistency",), "cite", 2, 2, "short", "ai",
                "both pages state the same value"),
    FindingType("claim_unsupported", ("claim_support",), "cite", 2, 2, "full", "ai",
                "a supporting study, source, certificate or figure is on the site"),
]

FINDING_TYPES: dict[str, FindingType] = {t.name: t for t in _TYPES}

# The 13 technical checks from the spec. page_type raises no finding of its own.
TECHNICAL_CHECKS = (
    "robots_ai_agents", "fetch_as_agent", "js_dependency", "robots_meta", "sitemap",
    "jsonld", "meta_headings", "facts_in_text", "page_type",
    "canonical", "facts_numeric", "author_date", "entity_details",
)
AI_TASKS = ("brand_clarity", "buyer_questions", "fact_consistency", "claim_support")


def type_for(check_or_task: str) -> FindingType:
    for t in _TYPES:
        if check_or_task in t.raised_by:
            return t
    raise KeyError(f"no finding type is raised by {check_or_task!r}")
