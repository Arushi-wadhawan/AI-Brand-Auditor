"""buyer_questions: can the site's own text answer what a buyer asks an AI assistant?

Twelve questions, chosen by the kind of business brand_clarity found (products, software,
services, content, other). The questions are about the site as a whole, as an assistant
would search it, so BM25 retrieves the best passages from every crawled page. Questions
go 4 to a call with their top 3 passages each, which keeps a call well under the
per-minute token limit: at most 3 calls.

- No passage shares a word with the question: unanswered, without asking the model.
- The model says unanswered: `buyer_question_unanswered`, naming the passages it read.
- Either way, if the crawl knows of a page it did not read whose URL fits the question
  (/shipping-policy for a delivery question), the answer is probably there. The finding
  is then marked unverified: severity 1, heuristic, naming that page to check. Known
  pages are those in the sitemap and those linked from crawled pages.
- The model says answered: the quote must verify, else the answer is dropped and counted
  (and no finding is raised: the model believed the site answers it).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel

from auditor import config, html_text
from auditor.ai.grounding import Drop, Grounder
from auditor.ai.llm import LLM, LLMError, LLMQuotaError, LLMUnavailable
from auditor.ai.passages import PassageIndex
from auditor.ai.tasks.common import (TaskOutput, ai_finding, coverage, format_passages, home_page,
                                     load_prompt, path_of, read_from)
from auditor.models import Page, Passage

TASK = "buyer_questions"


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    search: str  # extra words for BM25: the ways sites word the answer


# Words in a URL path that suggest a page answers the question, by question id. A path
# word matches a word here exactly, or by prefix when the word here has 5 or more letters
# ("returns" matches "return"; "careers" does not match "care").
PAGE_WORDS: dict[str, tuple[str, ...]] = {
    "price": ("pricing", "price", "plans", "rates", "fees", "tariff"),
    "free_trial": ("pricing", "plans", "trial"),
    "variants": ("size", "sizing"),
    "usage": ("care", "instructions"),
    "delivery_area": ("ship", "shipping", "deliver"),
    "shipping_cost": ("ship", "shipping", "deliver"),
    "returns": ("return", "refund", "exchange"),
    "warranty": ("warrant", "guarantee"),
    "guarantee": ("guarantee", "warrant"),
    "payment": ("payment", "billing"),
    "support": ("contact", "support", "help"),
    "contact": ("contact",),
    "where_to_buy": ("stockist", "retailer", "locator", "stores", "where"),
    "integrations": ("integration",),
    "security": ("security", "trust", "privacy", "compliance", "gdpr", "soc"),
    "onboarding": ("start", "onboard", "setup", "docs", "guide"),
    "cancel": ("cancel", "refund", "billing", "terms"),
    "platforms": ("download", "apps", "platform"),
    "customers": ("customer", "case-stud", "stories"),
    "difference": ("compare", "comparison", "alternative"),
    "area": ("locations", "areas", "cities", "coverage", "service-area"),
    "location": ("contact", "locations", "about"),
    "booking": ("book", "appointment", "quote"),
    "hours": ("contact", "hours", "locations"),
    "team": ("team", "about", "people"),
    "people": ("team", "about", "founder", "leadership"),
    "proof": ("review", "testimonial", "portfolio", "case-stud"),
    "policy": ("refund", "return", "cancel", "terms", "guarantee"),
    # (no 2-4 letter prefixes: they would match unrelated words)
    "authors": ("team", "staff", "masthead", "editor", "about"),
    "access": ("subscribe", "subscription", "membership", "pricing"),
    "standards": ("standards", "ethics", "correction", "editorial"),
    "ownership": ("about", "ownership", "owner"),
    "newsletter": ("newsletter", "apps"),
    "licensing": ("licens", "syndication", "permission", "reprint"),
    "advertising": ("advertis", "media-kit", "partner"),
    "start": ("start", "signup", "sign-up", "join"),
    "services": ("services",),
    "offer": ("services", "products"),
    "features": ("features",),
}
# Help and FAQ pages answer practical and policy questions, so they count as a likely page
# for these (and not for, say, how the product differs from alternatives).
_HELP_WORDS = ("faq", "help", "support")
_HELP_QUESTIONS = {
    "price", "free_trial", "delivery_area", "shipping_cost", "returns", "warranty", "guarantee",
    "payment", "support", "contact", "cancel", "policy", "access", "booking", "hours", "area",
    "onboarding", "platforms", "security",
}
# Articles under a blog or news section are not the page that states a policy
# (/blogs/baby-care/return-to-work is not a returns policy), unless it is the help section itself.
_ARTICLE_SECTION = re.compile(r"^(blogs?|news|articles?|stories|journal|posts?|insights|magazine|press|changelog)$", re.I)
# Product and catalogue pages sell things; they are not where a policy is stated.
_CATALOGUE_SECTION = re.compile(r"^(collections?|products?|shop|category|categories|c|p|item|items)$", re.I)
_YEAR = re.compile(r"^(19|20)\d\d$")
_MAX_SLUG_WORDS = 6  # a longer last segment is an article title, not a help or policy page
MAX_UNREAD_PAGES = 3

_P, _S, _V, _C, _O = "products", "software", "services", "content", "other"
QUESTIONS: dict[str, list[Question]] = {
    _P: [
        Question("price", "How much do the products cost?", "price cost mrp rs inr ₹ $ € £ sale offer"),
        Question("variants", "What sizes, colours or variants are available?", "size sizes colour color variant options pack capacity"),
        Question("materials", "What is it made of, or what are the ingredients?", "made material materials ingredients fabric contains composition"),
        Question("usage", "How do I use or care for the products?", "use how to instructions care wash directions apply"),
        Question("delivery_area", "Where do you deliver and how long does delivery take?", "delivery deliver shipping ship days dispatch pincode countries"),
        Question("shipping_cost", "How much does shipping cost?", "shipping delivery charges free shipping fee cost"),
        Question("returns", "What is the return or refund policy?", "return returns refund exchange days policy"),
        Question("warranty", "Is there a warranty or guarantee on the products?", "warranty guarantee guaranteed years replacement"),
        Question("payment", "What payment methods are accepted?", "payment pay cards upi cash on delivery cod wallet emi paypal"),
        Question("support", "How can I contact customer support?", "contact support email phone call whatsapp chat help customer care"),
        Question("audience", "Who are the products for, and are they right for me?", "for suitable ideal designed who skin type age"),
        Question("where_to_buy", "Where can I buy it: online, in shops, or on marketplaces?", "buy stores store shop online available marketplace retail"),
    ],
    _S: [
        Question("price", "How much does it cost, and what plans are there?", "pricing price plans plan per month year user seat cost"),
        Question("free_trial", "Is there a free trial or a free plan?", "free trial plan days no credit card"),
        Question("features", "What does it do; what are the main features?", "features feature does helps lets you"),
        Question("audience", "Who is it for?", "for teams businesses companies developers designed built"),
        Question("integrations", "What does it integrate with?", "integrations integrates connect api apps works with"),
        Question("security", "How is my data kept secure; which compliance standards does it meet?", "security secure soc gdpr iso compliance encryption privacy data"),
        Question("onboarding", "How do I get started or set it up?", "get started setup sign up install onboarding minutes"),
        Question("support", "What support is available?", "support help contact docs documentation email chat"),
        Question("cancel", "Can I cancel or get a refund?", "cancel cancellation refund anytime money back"),
        Question("platforms", "Which platforms or devices does it run on?", "platforms ios android mac windows linux web browser desktop mobile"),
        Question("difference", "How is it different from alternatives?", "different alternative compared vs unlike better why"),
        Question("customers", "Who uses it; are there customer stories?", "customers trusted case study stories companies use"),
    ],
    _V: [
        Question("services", "What services do you offer?", "services offer provide we do"),
        Question("price", "How much do the services cost, or how is the price set?", "price cost fee fees rates quote charges starting"),
        Question("area", "Which areas or locations do you serve?", "areas serve locations city cities near based region"),
        Question("booking", "How do I book or ask for a quote?", "book booking appointment quote request schedule contact"),
        Question("duration", "How long does it take?", "how long takes duration time days hours turnaround"),
        Question("team", "Who does the work, and what are their qualifications?", "team qualified certified experience experts staff licensed"),
        Question("guarantee", "Is the work guaranteed?", "guarantee guaranteed warranty satisfaction"),
        Question("hours", "When are you open or available?", "hours open opening timings monday sunday available"),
        Question("contact", "How can I contact you?", "contact phone email call address whatsapp"),
        Question("proof", "What do past customers say; are there examples of past work?", "reviews testimonials clients customers say portfolio work examples"),
        Question("cancel", "What is the cancellation or rescheduling policy?", "cancel cancellation reschedule policy refund"),
        Question("payment", "What payment methods do you accept?", "payment pay cards upi cash insurance"),
    ],
    _C: [
        Question("topics", "What topics does the site cover?", "topics cover news sections coverage about"),
        Question("authors", "Who writes and edits the content?", "editor editors writers journalists authors team staff"),
        Question("updates", "How often is it updated?", "updated daily weekly every published"),
        Question("access", "Is the content free, or do I need a subscription?", "subscribe subscription free paywall membership"),
        Question("price", "How much does a subscription cost?", "subscription price per month year cost plan"),
        Question("contact", "How do I contact the editors or report an error?", "contact editors corrections email tip"),
        Question("ownership", "Who owns or funds the publication?", "owned owner funded funding publisher company"),
        Question("standards", "What are the editorial standards and corrections policy?", "editorial standards policy corrections ethics principles"),
        Question("location", "Where is it based?", "based headquartered office located address"),
        Question("newsletter", "Is there a newsletter or an app?", "newsletter app email sign up download"),
        Question("licensing", "Can I republish or license the content?", "republish license licensing syndication permissions rights"),
        Question("advertising", "How do I advertise?", "advertise advertising partner sponsorship media kit"),
    ],
    _O: [
        Question("offer", "What does this organisation offer?", "offer provide products services we do"),
        Question("audience", "Who is it for?", "for customers people businesses designed"),
        Question("price", "How much do its products or services cost?", "price cost fee pricing free plans"),
        Question("location", "Where is it based, and which areas does it serve?", "based located address serve areas countries"),
        Question("start", "How do I get started?", "get started sign up join apply book order"),
        Question("contact", "How can I contact them?", "contact email phone address support"),
        Question("support", "What help or support is available?", "help support faq service"),
        Question("policy", "Is there a guarantee, refund or cancellation policy?", "guarantee refund cancellation return policy"),
        Question("payment", "What payment methods are accepted?", "payment pay cards upi"),
        Question("people", "Who is behind it?", "founded founder team about us people leadership"),
        Question("proof", "What do customers or users say?", "reviews testimonials customers say rated"),
        Question("difference", "How is it different from alternatives?", "different unlike why choose better"),
    ],
}


class Answer(BaseModel):
    question_id: str
    answered: bool
    answer: str
    quote: str
    passage_id: str


class BuyerAnswers(BaseModel):
    answers: list[Answer]


def candidates(question: Question, index: PassageIndex, k: int = config.BUYER_PASSAGES_PER_QUESTION) -> list[Passage]:
    return [h.passage for h in index.search(f"{question.text} {question.search}", k=k)]


def _prompt_for(batch: list[tuple[Question, list[Passage]]]) -> str:
    shown: list[Passage] = []
    lines = ["Questions:"]
    for q, cands in batch:
        lines.append(f"- {q.id}: {q.text} (passages: {', '.join(p.id for p in cands)})")
        shown += [p for p in cands if p not in shown]
    return "\n".join(lines) + "\n\nPassages:\n\n" + format_passages(shown)


def _path_words(url: str) -> list[str]:
    path = urlsplit(url).path.lower().removesuffix(".html").removesuffix(".htm")
    return [w for w in re.split(r"[/_.\-]+", path) if w]


def _segments(url: str) -> list[str]:
    return [s for s in urlsplit(url).path.lower().split("/") if s]


def unread_pages(pages: list[Page], known_urls: list[str]) -> list[str]:
    """Pages of the site the crawl knows of (sitemap, links on crawled pages) but did not read."""
    crawled = {html_text.normalise_url(u) for p in pages for u in (p.url, p.final_url)}
    origin = next((p.final_url for p in pages), "")
    found = list(known_urls)
    for p in pages:
        if p.status == 200:
            found += html_text.extract_links(p.rendered_html or p.raw_html or "", p.final_url)
    out = []
    for url in dict.fromkeys(html_text.normalise_url(u) for u in found if u.startswith("http")):
        if url in crawled or not html_text.same_site(url, origin) or not html_text.looks_like_page(url):
            continue
        out.append(url)
    return out


def _matches(word: str, stem: str) -> bool:
    return word == stem or (len(stem) >= 5 and word.startswith(stem))


def _is_help(segment: str) -> bool:
    return any(segment == h or segment.startswith(h + "-") or segment.startswith(h + "center")
               or segment == h + "s" for h in _HELP_WORDS)


def likely_pages(question: Question, unread: list[str], limit: int = MAX_UNREAD_PAGES) -> list[str]:
    """Unread pages whose URL suggests they answer the question; topic pages before help pages.

    Articles (under a blog or news section, dated, or with a long title slug) and catalogue
    pages are left out: they mention topics without stating the site's policy.
    """
    stems = PAGE_WORDS.get(question.id, ())
    if not stems:
        return []
    topic, help_pages = [], []
    for url in unread:
        segments = _segments(url)
        if not segments:
            continue
        last = segments[-1].removesuffix(".html").removesuffix(".htm")
        words = _path_words(url)
        if (any(_ARTICLE_SECTION.match(x) for x in segments[:-1]) and not _is_help(last)) \
                or any(_CATALOGUE_SECTION.match(x) for x in segments[:-1]) \
                or any(_YEAR.match(w) for w in words) \
                or len(re.split(r"[-_]+", last)) > _MAX_SLUG_WORDS:
            continue
        joined = "-".join(words)
        if any(_matches(w, st) for w in words for st in stems if "-" not in st) or any(
                st in joined for st in stems if "-" in st):
            topic.append(url)
        elif question.id in _HELP_QUESTIONS and any(_is_help(x.removesuffix(".html")) for x in segments):
            help_pages.append(url)
    ranked = sorted(topic, key=len) + sorted(help_pages, key=len)
    return ranked[:limit]


def run(pages: list[Page], index: PassageIndex, llm: LLM, grounder: Grounder, business_kind: str,
        known_urls: list[str] | None = None) -> TaskOutput:
    version, prompt = load_prompt(TASK)
    out = TaskOutput(TASK, version)
    home = home_page(pages)
    if home is None:
        out.error = "no page text to read"
        return out
    kind = business_kind if business_kind in QUESTIONS else _O
    questions = QUESTIONS[kind]
    with_cands = [(q, candidates(q, index)) for q in questions]
    unread = unread_pages(pages, known_urls or [])

    def unanswered(q: Question, cands: list[Passage], why: str) -> list[str]:
        cov = coverage(pages, cands)
        n = len(cov["crawled_pages"])
        read = (f"Closest passages read: {read_from(cands)}." if cands
                else "No passage on them mentions the topic.")
        likely = likely_pages(q, unread)
        if likely:
            evidence = (f'Unverified: none of the {n} crawled pages answers the buyer question "{q.text}", '
                        f'but the answer is likely on a page that was not crawled: '
                        f'{", ".join(path_of(u) for u in likely)}. Check that page. {read}')
        else:
            evidence = (f'None of the {n} crawled pages (listed in observed.crawled_pages) answers the buyer '
                        f'question "{q.text}" {read}')
        finding = ai_finding(
            TASK, home, evidence,
            {"question_id": q.id, "question": q.text, "business_kind": kind, **cov, "why": why,
             "verified": not likely, "likely_on_uncrawled_pages": likely},
            model=llm.model, prompt_version=version, severity=1 if likely else None,
        )
        finding.heuristic = bool(likely)
        out.findings.append(finding)
        return likely

    to_ask = []
    for q, cands in with_cands:
        if cands:
            to_ask.append((q, cands))
        else:
            likely = unanswered(q, cands, "no passage shares a word with the question")
            out.results.append({"question_id": q.id, "question": q.text, "passages": [p.id for p in cands],
                                "status": "no candidate passages", "likely_on_uncrawled_pages": likely})

    size = config.BUYER_QUESTIONS_PER_CALL
    for start in range(0, len(to_ask), size):
        batch = to_ask[start : start + size]
        try:
            reply: BuyerAnswers = llm.complete(
                task=TASK, prompt_version=version, system=prompt, user=_prompt_for(batch), output=BuyerAnswers)
        except LLMError as exc:
            # Keep what earlier calls found; the stage is reported partial.
            calls = -(-len(to_ask) // size)
            out.error = f"{exc} (call {start // size + 1} of {calls})"
            if isinstance(exc, (LLMQuotaError, LLMUnavailable)):
                break
            continue
        out.replies.append(reply.model_dump())
        by_id = {a.question_id.strip(): a for a in reply.answers}
        shown = {p.id for _, cands in batch for p in cands}
        for q, cands in batch:
            a = by_id.get(q.id)
            if a is None:
                out.results.append({"question_id": q.id, "question": q.text, "passages": [p.id for p in cands], "status": "dropped: model gave no answer"})
                grounder.drops.append(Drop(TASK, "", "", f"no entry for question {q.id}"))
            elif not a.answered:
                likely = unanswered(q, cands, "the model found no passage that answers it")
                out.results.append({"question_id": q.id, "question": q.text, "passages": [p.id for p in cands],
                                    "status": "not answered", "likely_on_uncrawled_pages": likely})
            elif grounder.verify(TASK, a.quote, a.passage_id, shown):
                out.results.append({"question_id": q.id, "question": q.text, "passages": [p.id for p in cands], "status": "grounded", "answer": a.answer,
                                    "quote": grounder.page_text(a.quote, a.passage_id), "passage_id": a.passage_id.strip()})
            else:
                out.results.append({"question_id": q.id, "question": q.text, "passages": [p.id for p in cands], "status": "dropped: " + grounder.drops[-1].reason,
                                    "answer": a.answer, "quote": a.quote, "passage_id": a.passage_id})
    return out

