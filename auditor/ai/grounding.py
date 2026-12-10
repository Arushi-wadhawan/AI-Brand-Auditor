"""Quote verification (plan, Day 4 step 4).

Every statement an AI task makes about the site carries a quote and the passage it came
from. The quote must appear in that passage, word for word, after both sides are
normalised the same way:

- Unicode NFKC, so look-alike forms (non-breaking spaces, full-width letters) match;
- curly quotes to straight quotes, hyphen look-alikes and en and em dashes to '-'
  (models often write a non-breaking hyphen where the page has '-'), '…' to '...';
- whitespace ignored entirely, and case ignored. Pages split words across tags
  (<b>Rs</b>499, <span>Shop</span><span>Men</span>), so the same words can arrive with or
  without a space between them.

Quotes the model wraps in quotation marks or ellipses are unwrapped first. Anything else
(a paraphrase, a wrong passage ID, a passage the model was not shown) fails: the item is
dropped and counted per task in run_log.json, and never becomes a finding or a reason
to skip one.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from auditor.models import Passage

_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "«": '"', "»": '"',
    "‐": "-", "‑": "-", "–": "-", "—": "-", "‒": "-", "−": "-",
    "­": None,  # soft hyphen: invisible on the page
    "…": "...",
})
_SPACE = re.compile(r"\s+")
_WRAP = "\"' .…"  # characters a model puts around a quote: quotation marks, ellipses, spaces
MIN_QUOTE_CHARS = 8  # shorter quotes ("Yes", "India") match almost anywhere and prove nothing


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").translate(_QUOTES)
    return _SPACE.sub(" ", text).strip().casefold()


def unwrap(quote: str) -> str:
    # Stripping a closing full stop too only makes the quote shorter, never looser.
    return normalise(quote).strip(_WRAP)


def _compact(text: str) -> str:
    return _SPACE.sub("", text)


@dataclass
class Drop:
    task: str
    passage_id: str
    quote: str
    reason: str


@dataclass
class Grounder:
    passages: dict[str, Passage]
    drops: list[Drop] = field(default_factory=list)
    checked: Counter = field(default_factory=Counter)

    @classmethod
    def of(cls, passages: list[Passage]) -> "Grounder":
        return cls({p.id: p for p in passages})

    def verify(self, task: str, quote: str, passage_id: str, shown: set[str] | None = None) -> bool:
        """True if `quote` is in passage `passage_id` (and that passage was shown to the model)."""
        self.checked[task] += 1
        reason = self.problem(quote, passage_id, shown)
        if reason:
            self.drops.append(Drop(task, passage_id, quote[:300], reason))
            return False
        return True

    def problem(self, quote: str, passage_id: str, shown: set[str] | None = None) -> str | None:
        passage = self.passages.get((passage_id or "").strip())
        if passage is None:
            return "no such passage"
        if shown is not None and passage.id not in shown:
            return "passage was not given to the model"
        q = unwrap(quote)
        if len(q) < MIN_QUOTE_CHARS:
            return "quote too short to verify"
        if _compact(q) not in _compact(normalise(passage.text)):
            return "quote not found in the passage"
        return None

    def page_text(self, quote: str, passage_id: str) -> str:
        """The passage's own words for a verified quote, so evidence shows the page's text,
        not the model's copy of it. Falls back to the quote if it cannot be located."""
        passage = self.passages.get((passage_id or "").strip())
        target = _compact(unwrap(quote))
        if passage is None or not target:
            return quote
        chars: list[str] = []
        origin: list[int] = []
        for i, ch in enumerate(passage.text):
            for c in _compact(normalise(ch)) if not ch.isspace() else "":
                chars.append(c)
                origin.append(i)
        start = "".join(chars).find(target)
        if start < 0:
            return quote
        return passage.text[origin[start] : origin[start + len(target) - 1] + 1]

    def drop_counts(self) -> dict[str, int]:
        return dict(Counter(d.task for d in self.drops))
