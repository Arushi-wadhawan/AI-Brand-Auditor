"""Split pages into numbered passages of ~80-150 words, and search them with BM25.

Passages are what the AI tasks read and what every AI quote must come from. The split
follows block boundaries in the HTML (paragraphs, list items, headings, cells), so a
quote never straddles two unrelated blocks. Code samples, menus, dialogs and cookie
banners are left out.

Menus, footers and banners repeat on every page. A line found on at least half the pages
(and on two or more) is kept only on the first page that has it, so it is searchable once
and does not crowd out page content.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from bs4 import NavigableString
from rank_bm25 import BM25Okapi

from auditor import config, html_text
from auditor.models import Page, Passage

_DROP = ("script", "style", "noscript", "template", "svg", "head", "nav", "form", "button",
         "select", "option", "iframe", "canvas", "pre", "code")
# Hidden parts, menus, and cookie or consent banners: not what the site says about itself.
_DROP_SELECTOR = (
    '[role="navigation"], [hidden], [aria-hidden="true"], [role="dialog"], [aria-modal="true"], '
    '[id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'
)
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_BLOCKS = _HEADINGS + (
    "p", "div", "li", "ul", "ol", "dl", "dt", "dd", "section", "article", "main", "aside",
    "header", "footer", "table", "tr", "td", "th", "caption", "blockquote", "figure",
    "figcaption", "pre", "address", "details", "summary", "br", "hr",
)
_HEADING_MARK = "\u0001"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9₹$€£])")
_SPACE = re.compile(r"\s+")


def block_lines(html: str) -> list[tuple[str, bool]]:
    """The page's visible text as (line, is_heading), one line per block element."""
    soup = html_text.soup_of(html)
    for tag in soup(_DROP):
        tag.decompose()
    for tag in soup.select(_DROP_SELECTOR):
        if tag.name not in ("html", "body", "main"):  # some sites put a consent class on <body>
            tag.decompose()
    for tag in soup.find_all(_BLOCKS):
        mark = _HEADING_MARK if tag.name in _HEADINGS else ""
        tag.insert_before(NavigableString("\n" + mark))
        tag.insert_after(NavigableString("\n"))
    lines: list[tuple[str, bool]] = []
    # Text nodes are joined with a space, so menus of adjacent links ("Shop Men", "Shop Women")
    # stay separate words. Grounding ignores whitespace, so "Rs 499" still matches "Rs499".
    for raw in soup.get_text(" ").split("\n"):
        heading = raw.lstrip().startswith(_HEADING_MARK)
        line = _SPACE.sub(" ", raw.replace(_HEADING_MARK, "")).strip()
        if line:
            lines.append((line, heading))
    return lines


def _words(text: str) -> int:
    return len(text.split())


def _units(lines: list[tuple[str, bool]], max_words: int) -> list[tuple[str, bool]]:
    """Lines, with any line longer than a passage cut at sentences, then at words."""
    out: list[tuple[str, bool]] = []
    for line, heading in lines:
        if _words(line) <= max_words:
            out.append((line, heading))
            continue
        for sentence in _SENTENCE_END.split(line):
            words = sentence.split()
            for i in range(0, len(words), max_words):
                out.append((" ".join(words[i : i + max_words]), False))
    return out


def chunk(lines: list[tuple[str, bool]], min_words: int = config.PASSAGE_MIN_WORDS,
          max_words: int = config.PASSAGE_MAX_WORDS) -> list[str]:
    """Group lines into passages of about min_words-max_words.

    A heading starts a new passage once the current one is long enough; a short last
    passage joins the one before it when the result stays near the limit, unless it starts
    with its own heading.
    """
    passages: list[list[str]] = []
    current: list[str] = []
    count = 0
    led_by_heading = False
    stretch = int(max_words * 1.3)
    for text, heading in _units(lines, max_words):
        n = _words(text)
        if current and (
            (heading and count >= min_words)
            or (count + n > max_words and count >= min_words)
            or count + n > stretch
        ):
            passages.append(current)
            current, count = [], 0
        if not current:
            led_by_heading = heading
        current.append(text)
        count += n
    if current:
        # A short tail under its own heading ("Delivery: ships in 3 days") stays on its own.
        if (passages and count < min_words and not led_by_heading
                and _words(" ".join(passages[-1])) + count <= stretch):
            passages[-1].extend(current)
        else:
            passages.append(current)
    return [" ".join(p) for p in passages]


def _source_html(page: Page) -> str:
    return page.rendered_html or page.raw_html or ""


def build_passages(pages: list[Page], boilerplate_share: float = config.BOILERPLATE_SHARE) -> list[Passage]:
    """Passages for every status-200 HTML page, numbered p-<page index>-<n>."""
    usable = [p for p in pages if p.status == 200 and _source_html(p)]
    lines_by_page = {p.index: block_lines(_source_html(p)) for p in usable}

    seen_on = Counter()
    for lines in lines_by_page.values():
        seen_on.update({line.lower() for line, _ in lines})
    threshold = max(2, boilerplate_share * len(usable))
    repeated = {line for line, n in seen_on.items() if n >= threshold}

    kept_once: set[str] = set()
    passages: list[Passage] = []
    for page in usable:
        lines = []
        for line, heading in lines_by_page[page.index]:
            key = line.lower()
            if key in repeated:
                if key in kept_once:
                    continue
                kept_once.add(key)
            lines.append((line, heading))
        for n, text in enumerate(chunk(lines), start=1):
            passages.append(Passage(id=f"p-{page.index}-{n}", url=page.final_url, page_index=page.index, text=text))
    return passages


_TOKEN = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    "a an and are as at be by can do does for from has have how i if in is it its me my "
    "of on or our so that the their them there they this to us was we what when where which "
    "who why will with you your".split()
)


def tokens(text: str) -> list[str]:
    return [t for t in (m.lower() for m in _TOKEN.findall(text)) if t not in _STOPWORDS]


@dataclass
class Hit:
    passage: Passage
    score: float


class PassageIndex:
    """BM25 over the passages of one run."""

    def __init__(self, passages: list[Passage]):
        self.passages = passages
        self.by_id = {p.id: p for p in passages}
        corpus = [tokens(p.text) for p in passages]
        self._token_sets = [set(c) for c in corpus]
        self._bm25 = BM25Okapi(corpus) if any(corpus) else None

    def search(self, query: str, k: int = 3) -> list[Hit]:
        """Top k passages that share at least one word with the query, best first."""
        if self._bm25 is None:
            return []
        q = tokens(query)
        if not q:
            return []
        scores = self._bm25.get_scores(q)
        q_set = set(q)
        hits = [
            Hit(p, float(s))
            for p, s, words in zip(self.passages, scores, self._token_sets)
            if q_set & words
        ]
        hits.sort(key=lambda h: (-h.score, h.passage.page_index, h.passage.id))
        return hits[:k]
