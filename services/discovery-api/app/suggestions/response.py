"""The autocomplete request and response, shared by the catalogue route and the demo route."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.analytics import normalize_query
from app.opensearch.products import SuggestPage
from app.search.lexical import has_cjk


class SuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    query: str = Field(min_length=1, max_length=100, description="The text typed so far.")
    limit: int = Field(default=5, ge=1, le=10, description="Most suggestions, and most products, returned.")
    locale: str | None = Field(default=None, min_length=2, max_length=16, pattern=r"^[A-Za-z0-9_-]+$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Suggestion(_Model):
    text: str
    kind: Literal["query", "brand", "category"]


class SuggestedProductResult(_Model):
    product_id: str
    title: str
    brand: str


class SuggestResponse(_Model):
    query: str
    suggestions: tuple[Suggestion, ...] = ()
    products: tuple[SuggestedProductResult, ...] = ()


def lookups_allowed(typed: str) -> bool:
    """Product, brand and category lookups need 2 characters, or 1 for Japanese and Chinese."""
    return len(typed) >= 2 or (len(typed) == 1 and has_cjk(typed))


def suggestion_response(
    typed: str, limit: int, completions: Sequence[str], page: SuggestPage | None
) -> SuggestResponse:
    """Query completions first, then brands, then categories: at most ``limit``, one per normalised text."""
    page = page or SuggestPage()
    seen: set[str] = set()
    chosen: list[Suggestion] = []
    groups: tuple[tuple[Literal["query", "brand", "category"], Sequence[str]], ...] = (
        ("query", completions), ("brand", page.brands), ("category", page.categories),
    )
    for kind, texts in groups:
        for text in texts:
            key = normalize_query(text)
            if key in seen or len(chosen) >= limit:
                continue
            seen.add(key)
            chosen.append(Suggestion(text=text, kind=kind))
    products = tuple(
        SuggestedProductResult(product_id=p.product_id, title=p.title, brand=p.brand) for p in page.products[:limit]
    )
    return SuggestResponse(query=typed, suggestions=tuple(chosen), products=products)
