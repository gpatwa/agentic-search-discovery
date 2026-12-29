"""Apply an account's synonyms and rules to one search. Deterministic: same query, rules and results, same order.

Order of operations on the ranked list (the top 100, or what keyword and vector fusion of two top 100s gives; the other
keyword matches follow it unchanged):

1. Hide: products a matching rule hides are removed (and from the matches that follow the top 100).
2. Boost and bury: each product's score is multiplied by the factor of every matching boost, and the list is re-sorted
   (ties keep their original order).
3. Pin: products are placed at fixed positions. Rules run in priority order, so the higher-priority rule wins a
   contested position; a pinned product that search did not find is fetched by ID, and one that does not exist (or is
   in another locale) is skipped.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime

from app.analytics import normalize_query
from app.engine.types import MAX_VARIANTS, ProductHit
from app.merchandising.models import Boost, Rule, SynonymSet
from app.search.lexical import has_cjk

MAX_MATCHING_RULES = 10

FetchProducts = Callable[[list[str]], dict[str, ProductHit]]


def contains_phrase(query: str, phrase: str) -> bool:
    """Whole words for spaced languages; characters for Japanese and Chinese, which have no spaces between words."""
    if has_cjk(phrase):
        return phrase in query
    return f" {phrase} " in f" {query} "


def _replace(query: str, phrase: str, replacement: str) -> str:
    if has_cjk(phrase):
        return query.replace(phrase, replacement)
    return re.sub(rf"(?<!\S){re.escape(phrase)}(?!\S)", lambda _m: replacement, query)


def expand(query: str, synonym_sets: Iterable[SynonymSet]) -> tuple[str, ...]:
    """Rewrites of ``query`` with each matching term of an enabled set replaced by its synonyms, at most
    ``MAX_VARIANTS``. Disabled sets are skipped."""
    normalized = normalize_query(query)
    variants: dict[str, None] = {}
    for synonym_set in synonym_sets:
        if not synonym_set.enabled:
            continue
        if synonym_set.kind == "two_way":
            mappings = [(term, [other for other in synonym_set.terms if other != term]) for term in synonym_set.terms]
        else:
            mappings = [(synonym_set.input or "", list(synonym_set.synonyms))]
        for term, replacements in mappings:
            if term and contains_phrase(normalized, term):
                for replacement in replacements:
                    variant = _replace(normalized, term, replacement)
                    if variant != normalized:
                        variants.setdefault(variant)
                break  # one term per set, so "tv television" does not loop through itself
        if len(variants) >= MAX_VARIANTS:
            break
    return tuple(variants)[:MAX_VARIANTS]


def _applies(rule: Rule, query: str, now: datetime) -> bool:
    if not rule.enabled:
        return False
    if (rule.starts_at and now < rule.starts_at) or (rule.ends_at and now >= rule.ends_at):
        return False
    condition = rule.condition
    if condition.match == "always":
        return True
    if condition.match == "is":
        return query == condition.query
    return contains_phrase(query, condition.query or "")


def matching_rules(rules: Iterable[Rule], query: str, now: datetime, *, typed: str | None = None) -> list[Rule]:
    """Rules that apply to ``query`` now, or to the text as ``typed`` when part of it was read as a price limit;
    highest priority first (then oldest), at most ``MAX_MATCHING_RULES``."""
    texts = {normalize_query(text) for text in (query, typed) if text is not None}
    matched = [rule for rule in rules if any(_applies(rule, text, now) for text in texts)]
    matched.sort(key=lambda rule: (-rule.priority, rule.created_at, rule.rule_id))
    return matched[:MAX_MATCHING_RULES]


def _field(hit: ProductHit, name: str) -> set[str]:
    """The comparable values of a boost field. An attribute can hold text, a boolean or a list of text; numbers do
    not match (a boost compares words, not magnitudes)."""
    if name == "product_id":
        return {hit.product_id}
    if name.startswith("attributes."):
        stored = hit.attributes.get(name.removeprefix("attributes."))
        items = stored if isinstance(stored, list) else [stored]
        return {
            normalize_query("true" if item else "false") if isinstance(item, bool) else normalize_query(item)
            for item in items
            if isinstance(item, (str, bool))
        }
    return {normalize_query(str(getattr(hit, name)))}


def _factor(hit: ProductHit, boosts: Sequence[Boost]) -> float:
    factor = 1.0
    for boost in boosts:
        wanted = set(boost.values) if boost.field == "product_id" else {normalize_query(v) for v in boost.values}
        if _field(hit, boost.field) & wanted:
            factor *= boost.factor
    return factor


def hidden_products(rules: Iterable[Rule]) -> set[str]:
    return {product_id for rule in rules for product_id in rule.hide}


def pinned_positions(rules: Sequence[Rule]) -> dict[int, str]:
    """The product pinned to each position; ``rules`` are in priority order, and a hidden product is not pinned."""
    hidden = hidden_products(rules)
    taken: dict[int, str] = {}
    for rule in rules:
        for pin in rule.pins:
            if pin.position not in taken and pin.product_id not in taken.values() and pin.product_id not in hidden:
                taken[pin.position] = pin.product_id
    return taken


def apply_rules(hits: list[ProductHit], rules: Sequence[Rule], fetch: FetchProducts) -> list[ProductHit]:
    """The ranked list after hiding, boosting and pinning (see the module docstring)."""
    if not rules:
        return hits
    hidden = hidden_products(rules)
    ranked = [hit for hit in hits if hit.product_id not in hidden]

    boosts = [boost for rule in rules for boost in rule.boosts]
    if boosts:
        scored = [(hit.score * _factor(hit, boosts), position, hit) for position, hit in enumerate(ranked)]
        scored.sort(key=lambda item: (-item[0], item[1]))
        ranked = [replace(hit, score=round(score, 8)) for score, _, hit in scored]

    taken = pinned_positions(rules)
    if not taken:
        return ranked
    by_id = {hit.product_id: hit for hit in ranked}
    missing = [product_id for product_id in taken.values() if product_id not in by_id]
    by_id.update(fetch(missing) if missing else {})
    pinned_ids = set(taken.values())
    result = [hit for hit in ranked if hit.product_id not in pinned_ids]
    for position in sorted(taken):
        hit = by_id.get(taken[position])
        if hit is not None:
            result.insert(min(position - 1, len(result)), hit)
    return result

