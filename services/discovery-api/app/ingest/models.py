"""Typed records for the file-based product ingest. Products are not experiences; see docs/DISCOVERY_ESCI_SCOPE.md."""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

QUARANTINE_REASONS = (
    "missing_product_id",
    "empty_title",
    "title_too_long",
    "control_characters",
    "field_too_long",
    "locale_mismatch",
    "conflicting_duplicate",
)


AttributeValue = Union[bool, int, float, str, list[str]]  # noqa: UP007 - evaluated by pydantic at runtime
ATTRIBUTE_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,39}$"
_ATTRIBUTE_KEY = re.compile(ATTRIBUTE_KEY_PATTERN)
MAX_ATTRIBUTES = 50
MAX_ATTRIBUTE_TEXT = 255
MAX_ATTRIBUTE_LIST = 20


def _clean_text(key: str, value: str) -> str:
    text = value.strip()
    if not 1 <= len(text) <= MAX_ATTRIBUTE_TEXT:
        raise ValueError(f"attribute '{key}': text must be 1 to {MAX_ATTRIBUTE_TEXT} characters")
    return text


def clean_attributes(value: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
    """The attributes as stored, texts trimmed; ``ValueError`` for a key or value outside the limits."""
    if len(value) > MAX_ATTRIBUTES:
        raise ValueError(f"at most {MAX_ATTRIBUTES} attributes per product")
    clean: dict[str, AttributeValue] = {}
    for key, item in value.items():
        check_attribute_key(key)
        if isinstance(item, bool):
            clean[key] = item
        elif isinstance(item, str):
            clean[key] = _clean_text(key, item)
        elif isinstance(item, (int, float)):
            if not math.isfinite(item):
                raise ValueError(f"attribute '{key}': numbers must be finite")
            clean[key] = item
        else:
            if not 1 <= len(item) <= MAX_ATTRIBUTE_LIST:
                raise ValueError(f"attribute '{key}': a list needs 1 to {MAX_ATTRIBUTE_LIST} items")
            clean[key] = [_clean_text(key, entry) for entry in item]
    return clean


def check_attribute_key(key: str) -> None:
    if not _ATTRIBUTE_KEY.match(key):
        raise ValueError(f"attribute key '{key[:50]}' must match {ATTRIBUTE_KEY_PATTERN}")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProductProvenance(_Model):
    """Where a subset came from. ``license_status`` stays ``unconfirmed`` until the owner records a decision."""

    dataset: Literal["esci", "fixture"]
    dataset_version: str = Field(min_length=1, max_length=128)
    citation: str = Field(min_length=1, max_length=512)
    license_status: Literal["unconfirmed", "confirmed_by_owner"] = "unconfirmed"
    synthetic: bool


class ProductRecord(_Model):
    product_id: str = Field(min_length=1, max_length=128)
    locale: str = Field(min_length=2, max_length=16)
    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=20000)
    bullets: str = Field(default="", max_length=20000)
    brand: str = Field(default="", max_length=255)
    color: str = Field(default="", max_length=255)
    attributes: dict[str, AttributeValue] = Field(
        default_factory=dict,
        description="Customer-defined fields (category, price, in_stock, ...) used for filtering and boosts.",
    )

    @field_validator("attributes")
    @classmethod
    def attributes_valid(cls, value: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
        return clean_attributes(value)

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title must be non-blank")
        return value


class QuarantinedRow(_Model):
    """A rejected row. The reason is a fixed code; row text is never copied into it."""

    product_id: str
    reason: str


class IngestManifest(_Model):
    """Everything needed to reproduce, audit and verify one subset."""

    provenance: ProductProvenance
    locale: str
    limit: int = Field(ge=1)
    seed: int
    products_file_sha256: str
    examples_file_sha256: str
    rows_read: int = Field(ge=0)
    candidates: int = Field(ge=0)
    selected: int = Field(ge=0)
    quarantined: dict[str, int]
    subset_checksum: str
    created_at: datetime


class IngestResult(_Model):
    records: tuple[ProductRecord, ...]
    quarantine: tuple[QuarantinedRow, ...]
    manifest: IngestManifest
