"""Merchandising rules and synonym sets, as an account writes them through the API.

Everything here is deterministic: no model is involved in matching or applying a rule. Queries and terms are compared
after the same normalisation the search log uses (NFKC, case-folded, spaces collapsed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.analytics import normalize_query
from app.ingest.models import ATTRIBUTE_KEY_PATTERN

MAX_PIN_POSITION = 100  # the reranked window is the top 100, so a deeper pin could never be seen


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class QuerySuggestion:
    """One mined query completion (app/suggestions). ``via_synonyms``: it found products only through synonyms."""

    text: str
    searches: int
    via_synonyms: bool


MAX_BLOCK_TERM = 100


class SuggestionBlockBody(_Model):
    """A word or phrase that no query completion may contain (whole words, or characters for Japanese and Chinese)."""

    term: str = Field(min_length=1, max_length=MAX_BLOCK_TERM)

    @field_validator("term")
    @classmethod
    def _normalised(cls, value: str) -> str:
        term = normalize_query(value)
        if not term:
            raise ValueError("term must not be blank")
        return term


class SuggestionBlock(SuggestionBlockBody):
    block_id: str
    created_at: datetime


class Condition(_Model):
    """When a rule applies. ``is``: the whole query equals ``query``. ``contains``: the query contains ``query`` as
    whole words (or, for Japanese and Chinese, as characters). ``always``: every query."""

    match: Literal["always", "is", "contains"]
    query: str | None = Field(default=None, max_length=256)

    @field_validator("query")
    @classmethod
    def _normalise(cls, value: str | None) -> str | None:
        return normalize_query(value) if value is not None else None

    @model_validator(mode="after")
    def _query_needed(self) -> Condition:
        if self.match == "always" and self.query:
            raise ValueError("an 'always' condition takes no query")
        if self.match != "always" and not self.query:
            raise ValueError(f"a '{self.match}' condition needs a query")
        return self


class Pin(_Model):
    product_id: str = Field(min_length=1, max_length=128)
    position: int = Field(ge=1, le=MAX_PIN_POSITION, description="1 is the first result.")


BOOST_FIELDS = ("product_id", "brand", "color", "locale")
_ATTRIBUTE_FIELD = re.compile(r"^attributes\.(" + ATTRIBUTE_KEY_PATTERN[1:-1] + ")$")


class Boost(_Model):
    """Multiply the score of products whose ``field`` is one of ``values``. A factor below 1 buries them.

    ``field`` is ``product_id``, ``brand``, ``color``, ``locale``, or ``attributes.<key>`` for a product attribute.
    """

    field: str
    values: tuple[str, ...] = Field(min_length=1, max_length=50)
    factor: float = Field(gt=0.0, le=100.0, allow_inf_nan=False)

    @field_validator("field")
    @classmethod
    def _known_field(cls, value: str) -> str:
        if value not in BOOST_FIELDS and not _ATTRIBUTE_FIELD.match(value):
            raise ValueError(f"field must be one of {', '.join(BOOST_FIELDS)} or attributes.<key>")
        return value

    @field_validator("values")
    @classmethod
    def _non_empty(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not value.strip() or len(value) > 255 for value in values):
            raise ValueError("values must be 1 to 255 characters")
        return values


class RuleBody(_Model):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    condition: Condition
    priority: int = Field(default=0, ge=0, le=1000, description="Higher runs first; it wins a contested pin position.")
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    pins: tuple[Pin, ...] = Field(default=(), max_length=20)
    boosts: tuple[Boost, ...] = Field(default=(), max_length=10)
    hide: tuple[str, ...] = Field(default=(), max_length=100, description="Product IDs never shown for this query.")

    @model_validator(mode="after")
    def _consistent(self) -> RuleBody:
        if not (self.pins or self.boosts or self.hide):
            raise ValueError("a rule needs at least one pin, boost or hidden product")
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        for moment in (self.starts_at, self.ends_at):
            if moment is not None and moment.tzinfo is None:
                raise ValueError("starts_at and ends_at need a time zone, for example 2026-12-24T00:00:00Z")
        if len({pin.position for pin in self.pins}) != len(self.pins):
            raise ValueError("two pins share a position")
        if {pin.product_id for pin in self.pins} & set(self.hide):
            raise ValueError("a product cannot be both pinned and hidden")
        return self


class Rule(RuleBody):
    rule_id: str
    created_at: datetime
    updated_at: datetime


class SynonymBody(_Model):
    """``two_way``: every term stands for every other (tv, television). ``one_way``: ``input`` also searches for
    ``synonyms``, but not the reverse (couch -> sofa). A disabled set (``enabled: false``) is stored but not used
    in search."""

    kind: Literal["two_way", "one_way"]
    enabled: bool = True
    terms: tuple[str, ...] = Field(default=(), max_length=20)
    input: str | None = Field(default=None, max_length=120)
    synonyms: tuple[str, ...] = Field(default=(), max_length=20)

    @field_validator("terms", "synonyms")
    @classmethod
    def _normalise_terms(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        clean = tuple(dict.fromkeys(normalize_query(value) for value in values))
        if any(not value or len(value) > 120 for value in clean):
            raise ValueError("terms must be 1 to 120 characters")
        return clean

    @field_validator("input")
    @classmethod
    def _normalise_input(cls, value: str | None) -> str | None:
        return normalize_query(value) if value is not None else None

    @model_validator(mode="after")
    def _shape(self) -> SynonymBody:
        if self.kind == "two_way":
            if self.input or self.synonyms or len(self.terms) < 2:
                raise ValueError("a two-way set needs at least two terms and no input or synonyms")
        else:
            if self.terms or not self.input or not self.synonyms:
                raise ValueError("a one-way set needs an input and at least one synonym, and no terms")
            if self.input in self.synonyms:
                raise ValueError("a one-way set cannot map a term to itself")
        return self


class SynonymSet(SynonymBody):
    synonym_id: str
    created_at: datetime


RewriteStatus = Literal["suggested", "approved", "rejected"]
MAX_SAMPLE_PRODUCTS = 3


class RewriteBody(_Model):
    """A query that finds nothing, and different wording to search instead. Both are normalised like the search log."""

    query: str = Field(min_length=1, max_length=256)
    rewrite: str = Field(min_length=1, max_length=120)

    @field_validator("query", "rewrite", mode="before")
    @classmethod
    def _normalise(cls, value: object) -> object:
        return normalize_query(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _differs(self) -> RewriteBody:
        if not self.query or not self.rewrite:
            raise ValueError("query and rewrite must not be blank")
        if self.query == self.rewrite:
            raise ValueError("the rewrite must differ from the query")
        return self


class QueryRewrite(RewriteBody):
    """A rewrite is used in search only once a person has approved it, and only when the query finds nothing."""

    rewrite_id: str
    status: RewriteStatus
    source: str = Field(description="Who proposed it: 'manual', or 'llm:<provider>' from the offline suggestion job.")
    products_found: int = Field(ge=0, description="How many products the rewrite returned when it was checked.")
    sample_product_ids: tuple[str, ...] = Field(default=(), max_length=MAX_SAMPLE_PRODUCTS)
    created_at: datetime
    updated_at: datetime
