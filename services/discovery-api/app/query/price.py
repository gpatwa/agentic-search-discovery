"""The price limit written in a query: "red sofa under $500" is "red sofa" with a price below 500. Deterministic.

An amount with a currency is always a price. A bare number is one only when it ends the query, so a size ("rug under
8 feet") stays text. Currencies are not converted: the amount is compared with the catalogue's own prices.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

# "$500", "US$1,299.99", "500 euros" or "500". Not "8ft", "1.000,00" or a longer number cut short.
_SIGN = r"[$£€¥₹]"


def _amount(name: str) -> str:
    return (
        rf"(?P<{name}_before>(?:us\s?)?{_SIGN}\s?)?(?P<{name}>(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d{{1,2}})?)"
        rf"(?:(?P<{name}_after>\s?(?:{_SIGN}|(?:dollars?|usd|euros?|eur|gbp)\b))|(?!\w|[.,]\d))"
    )


_PHRASE = re.compile(
    r"(?<!\w)(?:(?:and|but|for|from|at|priced|costing)\s+)*(?:"
    rf"(?P<between>between\s+)?{_amount('low')}\s*(?:-|–|\bto\b|\band\b)\s*{_amount('high')}"
    rf"|(?P<word>under|below|less\s+than|over|above|at\s+least)\s+{_amount('one')}"
    r")",
    re.IGNORECASE,
)
_BOUND = {"under": "lt", "below": "lt", "less than": "lt", "over": "gt", "above": "gt", "at least": "gte"}


@dataclass(frozen=True)
class PriceLimit:
    query: str  # the query without the words of the limit
    bounds: Mapping[str, float]  # at least one of gt, gte, lt and lte


def _read(match: re.Match[str]) -> tuple[dict[str, float], bool, bool]:
    """The bounds of one phrase, whether it names a currency, and whether it may be a price without one."""
    def value(name: str) -> float:
        return float(match[name].replace(",", ""))

    if match["word"]:
        bound = _BOUND[" ".join(match["word"].lower().split())]
        return {bound: value("one")}, bool(match["one_before"] or match["one_after"]), True
    low, high = sorted((value("low"), value("high")))
    currency = any(match[f"{name}_{side}"] for name in ("low", "high") for side in ("before", "after"))
    return {"gte": low, "lte": high}, currency, bool(match["between"])  # "ages 3 to 5" is not a price


def price_limit(query: str) -> PriceLimit | None:
    """The limit in ``query``; None when there is none, when limits conflict, or when nothing else is left to search."""
    bounds: dict[str, float] = {}
    rest = query
    end = len(query)  # everything from here on is part of a limit already read
    for match in reversed(list(_PHRASE.finditer(query))):
        found, currency, bare = _read(match)
        if not currency and not (bare and not query[match.end():end].strip(" \t.,!?")):
            continue
        if {b[0] for b in found} & {b[0] for b in bounds}:  # two lower or two upper limits
            return None
        bounds |= found
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
        end = match.start()
    low, high = (next((v for b, v in bounds.items() if b[0] == side), None) for side in "gl")
    rest = " ".join(rest.split()).strip(" ,.;!?-")
    if not bounds or not re.search(r"\w", rest) or (low is not None and high is not None and low > high):
        return None
    return PriceLimit(query=rest, bounds=bounds)
