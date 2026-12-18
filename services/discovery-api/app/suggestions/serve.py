"""Ranking the stored query completions for the text typed so far. Pure: no database, no cluster."""

from __future__ import annotations

from collections.abc import Sequence

from app.analytics import normalize_query
from app.merchandising import SynonymSet, expand
from app.merchandising.models import QuerySuggestion


def complete(
    suggestions: Sequence[QuerySuggestion], typed: str, synonyms: Sequence[SynonymSet], limit: int
) -> list[str]:
    """Completions that start with ``typed``, then those with a word that does; each group keeps the stored order
    (most searched first, then alphabetical). A completion that found products only through synonyms is dropped
    unless an enabled synonym set still applies to it."""
    prefix = normalize_query(typed)
    if not prefix or limit < 1:
        return []
    starts: list[str] = []
    words: list[str] = []
    for item in suggestions:
        text = item.text
        if text.startswith(prefix):
            group = starts
        elif f" {prefix}" in text:
            group = words
        else:
            continue
        if item.via_synonyms and not expand(text, synonyms):
            continue
        group.append(text)
    return (starts + words)[:limit]
