"""Which words of a query to spell-check, and what to replace them with. Deterministic and engine-neutral.

Only a word that no product contains is replaced, by a word from the catalogue one edit away. Measured on WANDS with
one typing error per query: allowing two edits did no better and turned unknown brand names into other words.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

from app.search.lexical import has_cjk

MIN_LENGTH = 4  # a shorter word is one edit from too many others
MAX_CHECKED = 10  # words of one query


def words(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"\w+", text.lower())))


def checkable(query: str, keep: Collection[str] = ()) -> tuple[str, ...]:
    """The words worth checking: not short, not a code with digits, not Japanese or Chinese, and not in ``keep``."""
    return tuple(
        w for w in words(query) if len(w) >= MIN_LENGTH and w.isalpha() and not has_cjk(w) and w not in keep
    )[:MAX_CHECKED]


def choose(together: Mapping[str, int]) -> str | None:
    """The candidate found with the rest of the query in the most products; None if none is found with it at all."""
    best = min(together, key=lambda w: (-together[w], w), default=None)
    return best if best is not None and together[best] > 0 else None


def replace(query: str, corrections: Mapping[str, str]) -> str:
    return re.sub(r"\w+", lambda m: corrections.get(m.group().lower(), m.group()), query)
