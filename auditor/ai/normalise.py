"""Make facts from different pages comparable (plan 5.7).

- Entities: lower-cased, brand name, possessives and punctuation removed.
- Variants: same treatment; no variant on both sides counts as the same variant.
- Values: a number and a unit, converted to one base unit per dimension (ml and l to ml,
  g and kg to g, mm/cm/m/inch to mm, months and years to days...). Currency symbols and
  codes are unified (₹, Rs, INR -> INR), and tax wording ("incl. of all taxes", "+ GST")
  is ignored.
- Two numbers differ when they are more than 1% apart. Values in different dimensions or
  currencies are not compared at all: 50 ml and 50 g, or $50 and ₹50, are not a conflict.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

TOLERANCE = 0.01

# unit -> (dimension, factor to the base unit)
_UNITS: dict[str, tuple[str, float]] = {}


def _add(dimension: str, factor: float, *names: str) -> None:
    for n in names:
        _UNITS[n] = (dimension, factor)


_add("volume_ml", 1, "ml", "millilitre", "millilitres", "milliliter", "milliliters", "mls")
_add("volume_ml", 10, "cl")
_add("volume_ml", 1000, "l", "litre", "litres", "liter", "liters", "ltr", "ltrs", "lt")
_add("volume_ml", 29.5735, "fl oz", "floz", "fluid ounce", "fluid ounces")
_add("mass_g", 0.001, "mg", "milligram", "milligrams")
_add("mass_g", 1, "g", "gm", "gms", "gram", "grams", "gr")
_add("mass_g", 1000, "kg", "kgs", "kilogram", "kilograms")
_add("mass_g", 28.3495, "oz", "ounce", "ounces")
_add("mass_g", 453.592, "lb", "lbs", "pound", "pounds")
_add("length_mm", 1, "mm", "millimetre", "millimetres", "millimeter", "millimeters")
_add("length_mm", 10, "cm", "centimetre", "centimetres", "centimeter", "centimeters")
_add("length_mm", 1000, "m", "metre", "metres", "meter", "meters")
_add("length_mm", 25.4, "in", "inch", "inches", '"')
_add("length_mm", 304.8, "ft", "foot", "feet")
_add("power_w", 1, "w", "watt", "watts")
_add("power_w", 1000, "kw", "kilowatt", "kilowatts")
_add("energy_wh", 1, "wh")
_add("energy_wh", 1000, "kwh")
_add("charge_mah", 1, "mah")
_add("data_gb", 0.001, "mb")
_add("data_gb", 1, "gb")
_add("data_gb", 1000, "tb")
_add("time_h", 1 / 60, "min", "mins", "minute", "minutes")
_add("time_h", 1, "h", "hr", "hrs", "hour", "hours")
_add("time_h", 24, "day", "days", "business day", "business days", "working day", "working days")
_add("time_h", 24 * 7, "week", "weeks", "wk", "wks")
_add("time_h", 24 * 30.4375, "month", "months", "mo", "mos")
_add("time_h", 24 * 365.25, "year", "years", "yr", "yrs")
_add("percent", 1, "%", "percent", "per cent")
_add("count", 1, "pcs", "pieces", "piece", "pack", "units", "unit", "count", "ct")

_CURRENCIES = {
    "₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "rupees": "INR", "rupee": "INR",
    "$": "USD", "usd": "USD", "us$": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "gbp": "GBP",
    "a$": "AUD", "aud": "AUD", "c$": "CAD", "cad": "CAD",
    "¥": "JPY", "jpy": "JPY", "aed": "AED", "sgd": "SGD", "s$": "SGD",
}
_TAX_WORDS = re.compile(
    r"\b(incl(usive)?\.?|including|excl(usive)?\.?|excluding|of all taxes|all taxes|taxes|tax|"
    r"\+?\s*gst|vat|mrp|only|approx\.?|about|from|starting at|starts at)\b|/-", re.I)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+")
_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20,
                 "thirty": 30, "sixty": 60, "ninety": 90, "hundred": 100}


@dataclass(frozen=True)
class Quantity:
    amount: float
    dimension: str  # "currency:INR", "volume_ml", ..., or "number" when no unit is known
    text: str  # the value as written, for evidence


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip()


def parse_quantity(value: str, unit: str = "") -> Quantity | None:
    """One number with its unit or currency, or None (no number, a range, or several numbers)."""
    written = f"{value} {unit}".strip()
    text = _TAX_WORDS.sub(" ", _plain(written))
    text = re.sub(r"(?<=\d) (?=\d{3}\b)", "", text)  # "1 499" -> "1499"
    numbers = _NUMBER.findall(text)
    if not numbers:
        words = [w for w in re.findall(r"[a-z]+", text) if w in _WORD_NUMBERS]
        if len(words) != 1:
            return None
        amount = float(_WORD_NUMBERS[words[0]])
        rest = text.replace(words[0], " ")
    else:
        if len(numbers) != 1:
            return None  # "₹499 - ₹999", "2 x 50 ml": not one value
        amount = float(numbers[0].replace(",", ""))
        rest = text.replace(numbers[0], " ")
    rest = rest.strip(" .:-")

    words = re.findall(r"[a-z]+\$?|[^\w\s.,]", rest)  # "rs", "us$", "₹", "$"
    for symbol, code in sorted(_CURRENCIES.items(), key=lambda kv: -len(kv[0])):
        if symbol.rstrip(".") in words:
            return Quantity(amount, f"currency:{code}", written)
    tokens = rest.replace(".", " ").split()
    for size in (2, 1):  # two-word units first ("fl oz", "business days")
        for i in range(len(tokens) - size + 1):
            name = " ".join(tokens[i : i + size])
            if name in _UNITS:
                dimension, factor = _UNITS[name]
                return Quantity(amount * factor, dimension, written)
    if rest in _UNITS:
        dimension, factor = _UNITS[rest]
        return Quantity(amount * factor, dimension, written)
    return Quantity(amount, "number", written)


def numbers_differ(a: Quantity, b: Quantity, tolerance: float = TOLERANCE) -> bool | None:
    """True if they conflict, False if they agree, None if they cannot be compared."""
    if a.dimension != b.dimension:
        return None
    biggest = max(abs(a.amount), abs(b.amount))
    if biggest == 0:
        return False
    return abs(a.amount - b.amount) / biggest > tolerance


_POSSESSIVE = re.compile(r"'s\b")
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)


def entity_key(name: str, brand: str = "") -> str:
    """'Acme® Steel Kettle (1.5 L)' with brand 'Acme' -> 'steel kettle 1 5 l'."""
    text = _plain(name)
    for word in _plain(brand).split():
        text = re.sub(rf"\b{re.escape(word)}\b", " ", text)
    text = _PUNCT.sub(" ", _POSSESSIVE.sub("", text))
    words = [w for w in text.split() if w not in ("the", "a", "an")]
    return " ".join(words)


def variant_key(variant: str | None, brand: str = "") -> str:
    """'' for no variant, so two facts without one match each other."""
    if not variant or _plain(variant) in ("null", "none", "n/a", "default", "standard", "-"):
        return ""
    return entity_key(variant, brand)


def text_key(value: str) -> str:
    return " ".join(_PUNCT.sub(" ", _plain(value)).split())


def texts_differ(a: str, b: str) -> bool:
    """Different only if they share no words and neither contains the other:
    'Made in India' vs 'India' agree; 'India' vs 'China' differ."""
    ka, kb = text_key(a), text_key(b)
    if not ka or not kb or ka == kb or ka in kb or kb in ka:
        return False
    return not (set(ka.split()) & set(kb.split()))
