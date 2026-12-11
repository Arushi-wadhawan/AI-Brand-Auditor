"""Data contracts shared by every stage (plan section 3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Area = Literal["access", "understand", "cite"]
PageType = Literal["home", "product", "category", "pricing", "faq", "blog", "about", "other"]
PAGE_TYPES: tuple[str, ...] = ("home", "product", "category", "pricing", "faq", "blog", "about", "other")


class ImgAlt(BaseModel):
    src: str
    alt: str = ""


class Page(BaseModel):
    """One crawled page. HTML is kept in memory but written to separate files, not pages.json."""

    index: int
    url: str
    final_url: str
    status: int | None
    content_type: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    page_type: PageType = "other"
    page_hash: str | None = None  # sha256 of the raw response body
    fetched_at: str
    discovered_via: list[Literal["start", "home", "sitemap"]] = Field(default_factory=list)

    raw_text: str = ""
    rendered_text: str | None = None  # None when the page was not rendered
    render_status: int | None = None
    render_error: str | None = None
    shows_error: str | None = None  # an error screen served with status 200, or a page that did not load
    title: str | None = None

    jsonld: list[Any] = Field(default_factory=list)
    jsonld_errors: list[str] = Field(default_factory=list)
    jsonld_types: list[str] = Field(default_factory=list)
    img_alts: list[ImgAlt] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    raw_html_file: str | None = None
    rendered_html_file: str | None = None
    raw_html: str = Field(default="", exclude=True)
    rendered_html: str | None = Field(default=None, exclude=True)


class Passage(BaseModel):
    id: str  # p-<page index>-<n>
    url: str
    page_index: int
    text: str


class Finding(BaseModel):
    finding_id: str  # <area>-<nnn>, unique within a run
    source: Literal["technical", "ai"]
    check: str
    finding_type: str
    area: Area
    url: str
    evidence: str
    observed: dict[str, Any] = Field(default_factory=dict)
    fetched_at: str
    page_hash: str | None = None
    severity: int = Field(ge=1, le=3)
    effort: int = Field(ge=1, le=3)
    model: str | None = None
    prompt_version: str | None = None
    passage_id: str | None = None
    heuristic: bool = False
    recommendation_id: str | None = None


class Recommendation(BaseModel):
    id: str  # rec-<nn>
    finding_type: str
    title: str
    what: str
    why: str
    area: Area
    finding_ids: list[str] = Field(min_length=1)
    severity: int = Field(ge=1, le=3)
    reach: int = Field(ge=1, le=3)
    effort: int = Field(ge=1, le=3)
    priority: float


class RunLog(BaseModel):
    site: str
    start_url: str
    mode: Literal["full", "demo"]
    max_pages: int
    started_at: str
    finished_at: str | None = None
    # Requests to the audited site and anything a rendered page loads, by host then method.
    site_requests: dict[str, dict[str, int]] = Field(default_factory=dict)
    browser_requests: dict[str, dict[str, int]] = Field(default_factory=dict)
    # Requests a page tried to make with another method; aborted before sending.
    browser_blocked: list[dict[str, str]] = Field(default_factory=list)
    browser_skipped_resources: int = 0
    browser_asset_cache_hits: int = 0  # scripts/stylesheets served from memory instead of re-fetched
    llm_model: str | None = None
    llm_calls: int = 0  # requests sent to the LLM API (retries included); separate from site requests
    llm_cache_hits: int = 0
    llm_tokens: int = 0
    grounding_checked: dict[str, int] = Field(default_factory=dict)  # quotes checked, per task
    grounding_drops: dict[str, int] = Field(default_factory=dict)  # quotes that failed, per task
    skipped_agent_fetches: list[dict[str, str]] = Field(default_factory=list)
    llms_txt: dict[str, Any] | None = None
    partial_stages: list[str] = Field(default_factory=list)
    robots: dict[str, Any] = Field(default_factory=dict)
    sitemap: dict[str, Any] = Field(default_factory=dict)
    crawl_skipped: list[dict[str, str]] = Field(default_factory=list)
    page_types: dict[str, int] = Field(default_factory=dict)
    crawl_blocked: str | None = None  # why nothing could be audited: the site refused or did not answer
    home_redirect: dict[str, str] | None = None  # {"from", "to"}: the home page sent us to another path
    section: str = ""  # e.g. "/in/en" when the URL named one country or language section
    notes: list[str] = Field(default_factory=list)

    def all_methods_read_only(self) -> bool:
        sent = list(self.site_requests.values()) + list(self.browser_requests.values())
        return all(m in ("GET", "HEAD") for counts in sent for m in counts)
