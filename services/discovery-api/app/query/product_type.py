"""What kind of product a query is about, voted by the products it finds first. Deterministic and engine-neutral.

The engine searches once, hands the type values of the top products to ``understand``, and boosts the values that come
back. The boost only reorders: it never adds or hides a product. The constants were measured on WANDS.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from app.engine.types import TypeShare, Understanding

# Attribute keys that say what a product is, the most specific convention first; the first one searched is used.
TYPE_ATTRIBUTES = ("product_type", "category", "product_category", "subcategory", "type", "categories")
RANK_OFFSET = 3  # a vote is 1/(rank + 3): higher results count more, but the first does not decide alone
MAX_VALUES = 5  # values one product may vote for, so a long list cannot dominate
OVERLAP_WEIGHT = 2.0  # a value named in the query gains up to 3x, by the part of the query it covers
LAST_WORD_BONUS = 2.0  # the last word of an English query is usually the thing itself ("sofa table" is a table)
TYPES_KEPT = 3  # enough for an ambiguous query without boosting the long tail


def type_attribute(searchable: Sequence[str]) -> str | None:
    """The attribute that names the product type, or None when none of the searched keys does."""
    return next((key for key in TYPE_ATTRIBUTES if key in searchable), None)


def fold_words(text: str) -> list[str]:
    """Lower-cased words with a simple plural fold, only to compare a query with type names."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in re.findall(r"\w+", text.lower())]


def understand(query: str, attribute: str, found: Iterable[object]) -> Understanding | None:
    """The likeliest types for ``query``. ``found`` holds each top product's stored value of ``attribute``, best first
    (text, a list of text, or None). None when no product has a type."""
    votes: dict[str, float] = {}
    for rank, stored in enumerate(found):
        values = stored if isinstance(stored, list) else [stored]
        named = dict.fromkeys(v for v in values if isinstance(v, str) and v.strip())
        for value in list(named)[:MAX_VALUES]:
            votes[value] = votes.get(value, 0.0) + 1 / (rank + RANK_OFFSET)
    if not votes:
        return None
    words = fold_words(query)
    total = sum(votes.values())
    shares = {value: vote / total for value, vote in votes.items()}
    for value in shares:
        named_words = set(fold_words(value))
        overlap = len(named_words & set(words))
        if overlap:
            last = LAST_WORD_BONUS if words[-1] in named_words else 0.0
            shares[value] *= 1 + OVERLAP_WEIGHT * overlap / len(words) + last
    total = sum(shares.values())
    kept = sorted(shares.items(), key=lambda item: (-item[1], item[0]))[:TYPES_KEPT]
    return Understanding(attribute=attribute, types=tuple(TypeShare(value, share / total) for value, share in kept))
