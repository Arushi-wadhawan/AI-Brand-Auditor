"""Walking parsed JSON-LD: find typed nodes at any depth and read their properties."""

from __future__ import annotations

from typing import Any, Iterator

ORG_TYPES = frozenset({
    "organization", "corporation", "localbusiness", "onlinestore", "onlinebusiness", "store",
    "brand", "ngo", "educationalorganization", "medicalorganization", "sportsorganization",
    "airline", "newsmediaorganization", "governmentorganization", "performinggroup",
})
# Schema.org has hundreds of LocalBusiness subtypes (Restaurant, Dentist, HomeGoodsStore ...).
# These endings catch them without listing each one.
_ORG_SUFFIXES = ("organization", "business", "store", "shop", "restaurant", "agency", "clinic",
                 "hotel", "school", "service")
PRODUCT_TYPES = frozenset({"product", "productgroup", "productmodel", "individualproduct", "vehicle", "car"})
ARTICLE_TYPES = frozenset({"article", "blogposting", "newsarticle", "techarticle", "report",
                           "scholarlyarticle", "socialmediaposting", "liveblogposting"})
FAQ_TYPES = frozenset({"faqpage"})


def types_of(node: dict) -> list[str]:
    t = node.get("@type")
    values = t if isinstance(t, list) else [t]
    return [v.split("/")[-1].lower() for v in values if isinstance(v, str)]


def is_org(node: dict) -> bool:
    return any(t in ORG_TYPES or t.endswith(_ORG_SUFFIXES) for t in types_of(node))


def nodes(objects: Any) -> Iterator[dict]:
    """Every dict in the JSON-LD, at any depth (@graph, mainEntity, publisher, offers ...)."""
    stack = [objects]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            yield node
            stack.extend(reversed([v for v in node.values() if isinstance(v, (dict, list))]))


def find(objects: Any, wanted: frozenset[str] | None = None, *, org: bool = False) -> list[dict]:
    out = []
    for n in nodes(objects):
        if (org and is_org(n)) or (wanted and set(types_of(n)) & wanted):
            out.append(n)
    return out


def has_value(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, dict)):
        return bool(v)
    return True


def as_list(v: Any) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def offer_prices(objects: Any) -> list[dict]:
    """Every Offer / AggregateOffer with a price, as {price, currency}."""
    found = []
    for n in nodes(objects):
        if not set(types_of(n)) & {"offer", "aggregateoffer"} and "price" not in n and "lowPrice" not in n:
            continue
        price = n.get("price", n.get("lowPrice"))
        if has_value(price):
            found.append({"price": str(price), "currency": n.get("priceCurrency")})
    return found
