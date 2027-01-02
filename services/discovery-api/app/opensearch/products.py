"""Index and search the ESCI-style product subset built by ``app.ingest`` (docs/DISCOVERY_ESCI_SCOPE.md, E3).

Products are a separate record type from experiences, so they get their own index and never touch the
experience catalog's mapping, aliases or retrieval. The index is derived: it can always be rebuilt from a
verified subset directory, and ``reconcile`` compares its document count to the subset manifest. Retrieval is
lexical unless the index was created with an ``EmbeddingSpec``: then each product also stores a model vector and
``hybrid_search_page`` fuses keyword and vector results by weighted reciprocal rank fusion.

How vectors are indexed is a vector profile, fixed when an index is created:

- ``accurate``: Lucene HNSW, full-precision vectors. The default.
- ``compact``: on-disk mode, which keeps 32x-compressed vectors in memory and rescores the top matches with the
  full-precision vectors on disk. For large catalogues where memory is the cost.
- ``exact``: no ANN graph; every vector is compared (``knn_score`` script). Perfect recall, cost grows with the
  catalogue, so for small catalogues.

All three report the same (1 + cosine) / 2 score, so fusion and the weak-match cut-off do not depend on the profile.
``rebuild_product_index`` moves an index to another profile or model behind an alias.

Run: ``python -m app.opensearch.products load --subset DIR [--index NAME]`` with DISCOVERY_OPENSEARCH_URL set.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Literal, Mapping, Sequence

from app.analytics import normalize_query
from app.config import settings_from_env
from app.engine.errors import BucketLimitExceeded, EngineError, IndexMissing

# Engine-neutral types, moved to app.engine.types; re-exported here for existing imports.
from app.engine.types import (  # noqa: F401
    DEFAULT_PRODUCT_INDEX,
    DEFAULT_VECTOR_PROFILE,
    FACET_BRAND,
    FACET_FOLDED,
    MAX_BUCKETS,
    MAX_VARIANTS,
    MAX_WINDOW,
    PRODUCT_INDEX_PREFIX,
    PRODUCT_MAPPING_VERSION,
    VECTOR_PROFILES,
    AttributeMapping,
    AttributeStats,
    AttributeUpdate,
    BucketSpec,
    DocumentEmbedder,
    EmbeddingSpec,
    Facet,
    FacetBucket,
    FacetValue,
    LoadEvidence,
    ProductHit,
    ProductPage,
    Rebuild,
    Rerank,
    StoredProduct,
    SuggestedProduct,
    SuggestPage,
    Understanding,
    UpdateEvidence,
    UpdateRefusal,
    VectorProfile,
    facet_kinds,
    interval_bucket_count,
    product_document_text,
)
from app.ingest import IngestError, ProductRecord, verify_subset
from app.ingest.models import MAX_ATTRIBUTE_LIST
from app.opensearch.client import OpenSearchClient, OpenSearchError, OpenSearchUnavailable
from app.query import spelling
from app.query.product_type import type_attribute, understand

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)

BATCH_SIZE = 500
TASK_POLL_BACKOFF_SECONDS = (0.5, 1.0, 2.0)  # waits before polling a task again when the cluster does not answer
TASK_CANCEL_WAIT_SECONDS = 30.0  # how long a stopped rebuild waits for its cancelled copy task to end
SEARCH_FIELDS = ("title^3", "brand^2", "color", "bullets", "description")
ATTRIBUTE_SEARCH_WEIGHT = 1  # a searchable attribute counts below the title and the brand
ATTRIBUTE_EXAMPLES = 3
# How text is indexed; an index with an older version needs a rebuild (2: plural folding, 3: lowercase copies).
TEXT_VERSION = 3
# The keyword matching rule, measured on WANDS.
MIN_SHOULD_MATCH = "2<75%"  # one or two words are all needed; longer queries about three quarters, across fields
WIDEN_BELOW = 10  # fewer products than a first page: any word counts instead
ALL_WORDS_BOOST = 5.0  # a product with every word ranks above one with only some
MAX_CANDIDATES = 8  # replacements weighed per misspelled word
VOTE_DEPTH = 30  # top products that vote on the product type
TYPE_BOOST = 10.0  # times a type's vote share: enough to reorder close scores, not to bury a strong text match
PRODUCT_FIELDS = ("product_id", "locale", "title", "description", "bullets", "brand", "color", "attributes")

def _vector_field(embedding: EmbeddingSpec) -> dict[str, object]:
    if embedding.profile == "compact":
        return {
            "type": "knn_vector", "dimension": embedding.dimensions, "space_type": "cosinesimil",
            "mode": "on_disk", "compression_level": "32x",
        }
    if embedding.profile == "exact":
        return {"type": "knn_vector", "dimension": embedding.dimensions, "space_type": "cosinesimil"}
    return {
        "type": "knn_vector",
        "dimension": embedding.dimensions,
        "method": {
            "name": "hnsw",
            "space_type": "cosinesimil",
            "engine": "lucene",
            "parameters": {"ef_construction": 128, "m": 16},
        },
    }


# Customer-defined attributes are mapped dynamically under ``attributes``; the first value seen fixes a key's type.
# Strings are keywords, whole and fractional numbers are doubles, booleans are booleans.
# A whole value in lowercase, so that values differing only in case are filtered and counted as one. The value as sent
# stays in the parent field and labels the facet. ``lowercase`` is OpenSearch's built-in normalizer.
LOWERCASE_COPY: dict[str, object] = {"type": "keyword", "ignore_above": 255, "normalizer": "lowercase"}
ATTRIBUTES_PROPERTY: dict[str, object] = {"type": "object", "dynamic": True}
ATTRIBUTE_DYNAMIC_TEMPLATES: list[dict[str, object]] = [
    {"attribute_strings": {
        "path_match": "attributes.*", "match_mapping_type": "string",
        # Filters and facets use ``.lower``, boosts the keyword; keyword search uses ``.text``. ``product_text`` is in the
        # settings of every v2 index, so this template can also be added to one made before attributes existed.
        "mapping": {
            "type": "keyword", "ignore_above": 255,
            "fields": {"text": {"type": "text", "analyzer": "product_text"}, "lower": LOWERCASE_COPY},
        },
    }},
    {"attribute_longs": {"path_match": "attributes.*", "match_mapping_type": "long", "mapping": {"type": "double"}}},
    {"attribute_doubles": {"path_match": "attributes.*", "match_mapping_type": "double", "mapping": {"type": "double"}}},
    {"attribute_booleans": {
        "path_match": "attributes.*", "match_mapping_type": "boolean", "mapping": {"type": "boolean"},
    }},
]


def product_mapping(embedding: EmbeddingSpec | None = None) -> dict[str, object]:
    """Strict mapping: an unexpected field is rejected rather than silently indexed."""
    text = {"type": "text", "analyzer": "product_text"}
    index_settings: dict[str, object] = {
        "number_of_shards": 1, "number_of_replicas": 0,
        # Three times the default: a text attribute is three fields, and a catalogue that fitted before must still fit.
        "mapping": {"total_fields": {"limit": 3000}},
    }
    meta: dict[str, object] = {"mapping_version": PRODUCT_MAPPING_VERSION, "text_version": TEXT_VERSION}
    properties: dict[str, object] = {
        "product_id": {"type": "keyword"},
        "locale": {"type": "keyword"},
        "title": text,
        "description": text,
        "bullets": text,
        "brand": {"type": "text", "analyzer": "product_text", "fields": {
            "raw": {"type": "keyword", "ignore_above": 255}, "lower": LOWERCASE_COPY,
        }},
        "color": text,
        "attributes": dict(ATTRIBUTES_PROPERTY),
    }
    if embedding is not None:
        if embedding.profile != "exact":  # exact search needs no ANN structures
            index_settings["knn"] = True
        meta["embedding_model_version"] = embedding.model_version
        meta["vector_profile"] = embedding.profile
        properties["embedding"] = _vector_field(embedding)
    return {
        "settings": {
            "index": index_settings,
            "analysis": {
                # Only folds plurals, so other languages are barely touched.
                "filter": {"plural_stem": {"type": "stemmer", "language": "minimal_english"}},
                "analyzer": {
                    "product_text": {
                        "type": "custom",
                        "tokenizer": "standard",
                        # keyword_repeat keeps the word as typed beside its stem, so autocomplete prefixes still match.
                        "filter": [
                            "cjk_width", "lowercase", "cjk_bigram", "keyword_repeat", "plural_stem",
                            "remove_duplicates",
                        ],
                    }
                },
            },
        },
        "mappings": {
            "dynamic": "strict",
            "_meta": meta,
            "dynamic_templates": list(ATTRIBUTE_DYNAMIC_TEMPLATES),
            "properties": properties,
        },
    }


@dataclass(frozen=True)
class Reconciliation:
    expected: int
    indexed: int

    @property
    def in_sync(self) -> bool:
        return self.expected == self.indexed


def ensure_product_index(
    client: OpenSearchClient, name: str = DEFAULT_PRODUCT_INDEX, embedding: EmbeddingSpec | None = None
) -> str:
    """Create the index if it is missing. An existing index keeps its mapping, with or without vectors."""
    if not client.index_exists(name):
        client.create_index(name, product_mapping(embedding))
    return name


def ensure_attributes_mapping(client: OpenSearchClient, index: str) -> bool:
    """Add the ``attributes`` mapping to an index made before attributes existed. True if it changed anything.

    Adding fields to an open index is allowed, so the mapping version is not bumped and no rebuild is needed.
    """
    mappings = next(iter(client.get_mapping(index).values()), {}).get("mappings", {})
    if "attributes" in mappings.get("properties", {}):
        return False
    client.put_mapping(index, {
        "dynamic_templates": list(ATTRIBUTE_DYNAMIC_TEMPLATES),
        "properties": {"attributes": dict(ATTRIBUTES_PROPERTY)},
    })
    return True


def index_embedding(client: OpenSearchClient, name: str) -> EmbeddingSpec | None:
    """The model and profile an existing index holds vectors for, or None for a lexical-only index.

    An index made before profiles existed has no recorded profile; it was built as ``accurate``.
    """
    mappings = next(iter(client.get_mapping(name).values()), {}).get("mappings", {})
    meta = mappings.get("_meta", {})
    model = meta.get("embedding_model_version")
    dimension = mappings.get("properties", {}).get("embedding", {}).get("dimension")
    if not isinstance(model, str) or not isinstance(dimension, int):
        return None
    profile = meta.get("vector_profile", DEFAULT_VECTOR_PROFILE)
    return EmbeddingSpec(
        model_version=model, dimensions=dimension,
        profile=profile if profile in VECTOR_PROFILES else DEFAULT_VECTOR_PROFILE,
    )


def _dated(alias: str) -> str:
    return f"{alias}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"


def create_aliased_index(client: OpenSearchClient, alias: str, embedding: EmbeddingSpec | None) -> str:
    """Create a dated concrete index behind ``alias``, so it can later be rebuilt and swapped without downtime."""
    concrete = _dated(alias)
    client.create_index(concrete, {**product_mapping(embedding), "aliases": {alias: {"is_write_index": True}}})
    return concrete


def create_staging_index(client: OpenSearchClient, alias: str, embedding: EmbeddingSpec | None) -> str:
    """A dated index for ``alias`` without the alias: filled first, swapped in later."""
    name = _dated(alias)
    client.create_index(name, product_mapping(embedding))
    return name


def swap_alias(client: OpenSearchClient, alias: str, target: str) -> None:
    """Point ``alias`` at ``target`` in one atomic step and remove what it pointed at before. Three cases: an alias,
    a plain index from before aliases (replaced in the same step), and nothing yet."""
    targets = client.alias_targets(alias)
    previous = [name for name in targets if name != target]
    actions: list[Mapping[str, Any]] = [{"add": {"index": target, "alias": alias, "is_write_index": True}}]
    if targets:
        actions += [{"remove": {"index": name, "alias": alias}} for name in previous]
    elif client.index_exists(alias):
        actions.append({"remove_index": {"index": alias}})
    client.update_aliases(actions)
    for name in previous:
        try:
            client.delete_index(name)
        except OpenSearchError as exc:  # the swap is done: an unused index is left for the sweep to remove
            logger.warning("the previous index was not deleted after a swap: %s", exc)


def rebuild_product_index(
    client: OpenSearchClient,
    alias: str,
    embedding: EmbeddingSpec | None,
    *,
    embed: DocumentEmbedder | None = None,
    progress: Callable[[int, int], None] | None = None,
    poll_seconds: float = 1.0,
    before_swap: Callable[[], None] | None = None,
) -> Rebuild | None:
    """Copy the products behind ``alias`` into a new index built for ``embedding`` and swap the alias to it.

    Vectors are copied inside the cluster when they come from the same model; otherwise every product is embedded
    again with ``embed``. Searches keep working on the old index until the swap, which is atomic. If ``alias`` is a
    plain index from before aliases were used, the swap replaces it. Returns None when there is nothing to rebuild.
    Writes to the old index during the copy are not carried over, so the caller must hold them off.

    ``progress(done, total)`` is called as products are copied: after each batch when embedding again, and every
    ``poll_seconds`` from the cluster's task when copying inside it. ``before_swap()`` is called just before the swap.
    An exception from either aborts the rebuild: a copy task is cancelled and the new index deleted.
    """
    if not client.index_exists(alias):
        return None
    targets = client.alias_targets(alias)
    previous = targets[0] if targets else alias
    current = index_embedding(client, alias)
    reuse = embedding is not None and embedding.same_model(current)
    if embedding is not None and not reuse and embed is None:
        raise ValueError("the products need embedding for this model, so an embedder is required")
    target = _dated(alias)
    client.create_index(target, product_mapping(embedding))
    swapping = False
    try:
        total = client.count(previous)
        if progress is not None:
            progress(0, total)
        if reuse or embedding is None:
            source: dict[str, object] = {"index": previous}
            if embedding is None:
                source["_source"] = list(PRODUCT_FIELDS)
            _copy_in_cluster(client, source, target, total, progress, poll_seconds)
            client.refresh(target)
        else:
            load_products(client, _scan_records(client, previous), target, embed=embed, progress=progress, total=total)
        expected, copied = client.count(previous), client.count(target)
        if copied != expected:
            raise OpenSearchError(f"rebuild copied {copied} of {expected} products")
        if before_swap is not None:
            before_swap()
        swapping = True
        swap_alias(client, alias, target)
    except BaseException:
        _discard(client, alias, target, swapping)
        raise
    return Rebuild(previous_index=previous, index=target, documents=copied, reused_vectors=reuse)


def _discard(client: OpenSearchClient, alias: str, target: str, swapping: bool) -> None:
    """Best effort: delete the new index after a failed rebuild. Once the swap was sent it may have been applied even
    though its answer failed (a timeout, say), so the alias is read again first, and an index it points at is kept."""
    try:
        if swapping and target in client.alias_targets(alias):
            logger.warning("a rebuild's swap failed but was applied; the new index is kept")
            return
        client.delete_index(target)
    except OpenSearchError:
        pass  # the original failure matters more; the sweep removes an unused index later


def _copy_in_cluster(
    client: OpenSearchClient,
    source: dict[str, object],
    target: str,
    total: int,
    progress: Callable[[int, int], None] | None,
    poll_seconds: float,
) -> None:
    """Run a reindex as a cluster task and wait for it, reporting its counts. Raises if any document failed."""
    task = client.start_reindex(source, target)
    try:
        while True:
            status = _poll_task(client, task)
            counts = status.get("task", {}).get("status", {})
            if progress is not None:
                progress(
                    int(counts.get("created", 0)) + int(counts.get("updated", 0)), int(counts.get("total") or total)
                )
            if status.get("completed"):
                break
            if poll_seconds > 0:
                time.sleep(poll_seconds)
    except BaseException:
        _stop_task(client, task, poll_seconds)
        raise
    error = status.get("error")
    failures = status.get("response", {}).get("failures")
    if error:
        kind = error.get("type") if isinstance(error, dict) else None
        raise OpenSearchError(f"reindex task failed{f' ({kind})' if isinstance(kind, str) else ''}")
    if failures:
        raise OpenSearchError(f"reindex had {len(failures)} failures")


def _poll_task(client: OpenSearchClient, task: str) -> dict[str, Any]:
    """The task's status, asked again after a short wait while the cluster does not answer."""
    for delay in TASK_POLL_BACKOFF_SECONDS:
        try:
            return client.task_status(task)
        except OpenSearchUnavailable:
            time.sleep(delay)
    return client.task_status(task)


def _stop_task(client: OpenSearchClient, task: str, poll_seconds: float) -> None:
    """Best effort: cancel the copy and wait for it to end, so a late batch cannot recreate the deleted index."""
    try:
        client.cancel_task(task)
    except OpenSearchError:
        pass  # the failure that stopped the rebuild matters more
    deadline = time.monotonic() + TASK_CANCEL_WAIT_SECONDS
    polls = 0
    while time.monotonic() < deadline:
        try:
            if client.task_status(task).get("completed"):
                return
        except OpenSearchError:
            pass
        polls += 1
        if poll_seconds > 0:
            time.sleep(max(poll_seconds, 0.2))
        elif polls >= 50:
            break
    logger.warning(
        "a cancelled copy task had not ended when its rebuild stopped; a late batch may recreate the new index, "
        "which the sweep removes later"
    )


def _scan_records(client: OpenSearchClient, index: str, page: int = BATCH_SIZE) -> Iterator[ProductRecord]:
    """Every product in ``index``, in ``product_id`` order, without vectors."""
    after: list[object] | None = None
    while True:
        body: dict[str, object] = {"size": page, "_source": list(PRODUCT_FIELDS), "sort": [{"product_id": "asc"}]}
        if after is not None:
            body["search_after"] = after
        hits = client.search(index, body).get("hits", {}).get("hits", [])
        for hit in hits:
            source = hit["_source"]
            yield ProductRecord.model_validate({field: source[field] for field in PRODUCT_FIELDS if field in source})
        if len(hits) < page:
            return
        after = hits[-1]["sort"]


def _document(record: ProductRecord) -> dict[str, object]:
    """What is indexed. Empty attributes are left out, so an index made before attributes existed still accepts it."""
    document = record.model_dump(mode="json")
    if not document["attributes"]:
        del document["attributes"]
    return document


def load_products(
    client: OpenSearchClient,
    records: Iterable[ProductRecord],
    index: str = DEFAULT_PRODUCT_INDEX,
    *,
    embed: DocumentEmbedder | None = None,
    progress: Callable[[int, int], None] | None = None,
    total: int = 0,
    create: bool = True,
) -> LoadEvidence:
    """Upsert products by ``product_id`` in batches; re-running with the same records changes nothing.

    ``progress(done, total)`` is called after each batch with the products written or refused so far and the
    caller's ``total`` (0 if unknown).

    With ``embed`` each product also gets a vector, so the index must have been created with an ``EmbeddingSpec``
    for the same model. An embedding failure raises before that batch is written.

    With ``create`` False a missing index is an error, not a new index with a default mapping.
    """
    if create:
        ensure_product_index(client, index)
    elif not client.index_exists(index):
        raise IndexMissing("the index to load into does not exist")
    received = accepted = 0
    failed: list[str] = []
    batch: list[ProductRecord] = []

    def flush() -> None:
        nonlocal accepted
        if not batch:
            return
        documents: list[tuple[str, dict[str, object]]] = [(r.product_id, _document(r)) for r in batch]
        if embed is not None:
            vectors = embed([product_document_text(r) for r in batch])
            for (_, document), vector in zip(documents, vectors, strict=True):
                if vector is not None:
                    document["embedding"] = list(vector)
        for (document_id, _), status in zip(documents, client.bulk(index, documents)):
            if status in (200, 201):
                accepted += 1
            else:
                failed.append(document_id)
        batch.clear()
        if progress is not None:
            progress(accepted + len(failed), total)

    for record in records:
        received += 1
        batch.append(record)
        if len(batch) >= BATCH_SIZE:
            flush()
    flush()
    client.refresh(index)
    return LoadEvidence(received=received, accepted=accepted, failed=tuple(failed))


def stored_products(client: OpenSearchClient, index: str, product_ids: Sequence[str]) -> dict[str, StoredProduct]:
    """The stored products with these IDs, vectors included."""
    distinct = list(dict.fromkeys(product_ids))
    if not distinct:
        return {}
    body = {"size": len(distinct), "_source": [*PRODUCT_FIELDS, "embedding"], "query": {"ids": {"values": distinct}}}
    found: dict[str, StoredProduct] = {}
    for hit in client.search(index, body).get("hits", {}).get("hits", []):
        source = hit["_source"]
        record = ProductRecord.model_validate({field: source[field] for field in PRODUCT_FIELDS if field in source})
        vector = source.get("embedding")
        found[str(hit["_id"])] = StoredProduct(record, None if vector is None else tuple(vector))
    return found


def product_ids(client: OpenSearchClient, index: str, after: str | None, limit: int) -> list[str]:
    body: dict[str, object] = {"size": limit, "_source": False, "sort": [{"product_id": "asc"}]}
    if after is not None:
        body["search_after"] = [after]
    return [str(hit["_id"]) for hit in client.search(index, body).get("hits", {}).get("hits", [])]


# Runs inside the cluster, one product at a time, so two updates to the same product cannot lose each other's changes.
# The values are parameters, never part of the source: the cluster compiles the script once.
_ATTRIBUTE_LIMIT = "attribute_limit_exceeded"
_UPDATE_SCRIPT = f"""
if (ctx._source.attributes == null) {{ ctx._source.attributes = [:]; }}
def attributes = ctx._source.attributes;
boolean changed = false;
for (key in params.remove) {{
  if (attributes.containsKey(key)) {{ attributes.remove(key); changed = true; }}
}}
for (entry in params.set.entrySet()) {{
  if (!entry.getValue().equals(attributes.get(entry.getKey()))) {{
    attributes[entry.getKey()] = entry.getValue();
    changed = true;
  }}
}}
if (!changed) {{ ctx.op = 'none'; return; }}
if (attributes.size() > params.max) {{ throw new IllegalArgumentException('{_ATTRIBUTE_LIMIT}'); }}
if (attributes.isEmpty()) {{ ctx._source.remove('attributes'); }}
"""


def _refusal(result: Mapping[str, Any]) -> UpdateRefusal:
    status = int(result.get("status", 500))
    if status == 400:
        return "too_many_attributes" if _ATTRIBUTE_LIMIT in json.dumps(result.get("error")) else "type_conflict"
    return "busy"  # another write to the product kept winning (409), or the cluster is overloaded


def update_attributes(
    client: OpenSearchClient, index: str, updates: Sequence[AttributeUpdate], *, max_attributes: int
) -> UpdateEvidence:
    """Set and remove attributes on products the index holds. The rest of the document stays, its vector included:
    attributes are not part of the embedded text (``product_document_text``), so no embedding is needed."""
    accepted = 0
    not_found: list[str] = []
    failed: list[tuple[str, UpdateRefusal]] = []
    for start in range(0, len(updates), BATCH_SIZE):
        batch = updates[start : start + BATCH_SIZE]
        lines: list[Mapping[str, Any]] = []
        for update in batch:
            lines.append({"update": {"_index": index, "_id": update.product_id, "retry_on_conflict": 3}})
            params = {"set": dict(update.set), "remove": list(update.remove), "max": max_attributes}
            lines.append({"script": {"lang": "painless", "source": _UPDATE_SCRIPT, "params": params}})
        for update, result in zip(batch, client.bulk_actions(lines, len(batch)), strict=True):
            status = int(result.get("status", 500))
            if status == 200:
                accepted += 1
            elif status == 404:
                not_found.append(update.product_id)
            else:
                failed.append((update.product_id, _refusal(result)))
    client.refresh(index)
    return UpdateEvidence(accepted=accepted, not_found=tuple(not_found), failed=tuple(failed))


def delete_products(client: OpenSearchClient, index: str, product_ids: Sequence[str]) -> list[str]:
    """Delete products by ID; returns the IDs the index did not hold. Deleting again is harmless."""
    lines = [{"delete": {"_index": index, "_id": product_id}} for product_id in product_ids]
    missing: list[str] = []
    refused = 0
    for product_id, result in zip(product_ids, client.bulk_actions(lines, len(lines)), strict=True):
        status = int(result.get("status", 500))
        if status == 404:
            missing.append(product_id)
        elif status != 200:
            refused += 1
    client.refresh(index)
    if refused:
        raise OpenSearchUnavailable(f"{refused} deletes were refused")
    return missing


def reconcile(client: OpenSearchClient, expected: int, index: str = DEFAULT_PRODUCT_INDEX) -> Reconciliation:
    return Reconciliation(expected=expected, indexed=client.count(index))


class ProductRetriever:
    """A callable ``(query, k) -> product ids`` so it plugs into ``evaluation.product_search.evaluate``."""

    def __init__(self, client: OpenSearchClient, index: str = DEFAULT_PRODUCT_INDEX) -> None:
        self._client = client
        self._index = index

    def __call__(self, query: str, k: int) -> list[str]:
        text = query.strip()
        if not text or k < 1:
            return []
        body = {
            "size": k,
            "_source": False,
            "query": {"multi_match": {"query": text, "fields": list(SEARCH_FIELDS), "type": "best_fields"}},
            "sort": ["_score", {"product_id": "asc"}],
        }
        hits = self._client.search(self._index, body).get("hits", {}).get("hits", [])
        return [str(hit["_id"]) for hit in hits]


SNIPPET_CHARS = 240
HYBRID_DEPTH = 100  # results each side contributes to fusion, as in scripts/fusion_weight_benchmark.py
RRF_K = 60
# Lucene reports cosine similarity as (1 + cosine) / 2; below this (cosine 0.25) a vector match is treated as noise,
# the same cut-off experience search uses (app/routes/search.py).
MIN_VECTOR_SCORE = 0.625
_DISPLAY_FIELDS = ["title", "brand", "color", "bullets", "description", "locale", "attributes"]
# The products ranked here are far more than a page shows, and reading their texts costs more than finding them. So
# they are fetched with what ranking needs: for rules the fields a boost can match, otherwise the ID alone, from the
# column store. The page's own products are read in full at the end.
_RULE_FIELDS = ["brand", "color", "locale", "attributes"]
_ID_ONLY: dict[str, object] = {"stored_fields": "_none_", "docvalue_fields": ["product_id"]}


def _returned(source: Sequence[str] | None) -> dict[str, object]:
    """What each hit carries: the ``source`` fields, or with None its ID alone (see ``_product_id``)."""
    return dict(_ID_ONLY) if source is None else {"_source": list(source)}


def _product_id(hit: Mapping[str, Any]) -> str:
    return str(hit["_id"] if "_id" in hit else hit["fields"]["product_id"][0])


def _snippet(source: dict[str, object]) -> str:
    text = str(source.get("bullets") or source.get("description") or "").strip()
    return text if len(text) <= SNIPPET_CHARS else text[: SNIPPET_CHARS - 1].rstrip() + "…"


def _hit(hit: dict[str, Any], score: float) -> ProductHit:
    source = hit.get("_source", {})
    attributes = source.get("attributes")
    return ProductHit(
        product_id=_product_id(hit),
        title=str(source.get("title", "")),
        brand=str(source.get("brand", "")),
        color=str(source.get("color", "")),
        snippet=_snippet(source),
        score=score,
        locale=str(source.get("locale", "")),
        attributes=dict(attributes) if isinstance(attributes, dict) else {},
    )


_RANGE_BOUNDS = ("gte", "gt", "lte", "lt")


def _text_terms(path: str, value: str) -> list[dict[str, object]]:
    """Ways a text value may match. The lowercase copy ignores case in every alphabet; an index made before it (where
    the sub-field matches nothing) has only the first, which ignores case in A to Z alone."""
    return [{"term": {path: {"value": value, "case_insensitive": True}}}, {"term": {f"{path}.lower": value}}]


def _attribute_clause(key: str, value: object) -> dict[str, object]:
    path = f"attributes.{key}"
    if isinstance(value, bool):
        return {"term": {path: value}}
    if isinstance(value, str):
        return {"bool": {"should": _text_terms(path, value), "minimum_should_match": 1}}
    if isinstance(value, (list, tuple)):
        terms = [term for item in value for term in _text_terms(path, item)]
        return {"bool": {"should": terms, "minimum_should_match": 1}}
    if isinstance(value, Mapping):
        return {"range": {path: {bound: value[bound] for bound in _RANGE_BOUNDS if bound in value}}}
    raise ValueError(f"unsupported filter for '{key}'")


def attribute_filters(filters: Mapping[str, object] | None) -> list[dict[str, object]]:
    """OpenSearch clauses for attribute filters, all of which a product must satisfy.

    A string matches the attribute exactly, ignoring case; a list matches any of its strings; a bool matches the
    boolean; a mapping with ``gte``, ``gt``, ``lte`` or ``lt`` is a numeric range.
    """
    return [_attribute_clause(key, value) for key, value in (filters or {}).items()]


# Facets -----------------------------------------------------------------------------------------------------------

# What a facet key is, by index mapping: attribute keys map to their type; ``brand`` is the brand field; None means
# no product has that key, so it has no values.
FacetKind = Literal["keyword", "boolean", "double", "brand", "folded"]
_LABEL_AGG = "spellings"
# Spellings read per counted value. In a list attribute they come mixed with the product's other values, of which a
# product has at most this many, so a value with one spelling always finds it.
_LABEL_SIZE = MAX_ATTRIBUTE_LIST
_FACET_TYPES = ("keyword", "boolean", "double")


def attribute_mapping(client: OpenSearchClient, index: str) -> AttributeMapping:
    """The mapped type of each attribute key the index has seen (``keyword``, ``boolean`` or ``double``), and the
    keyword keys that have the ``.text`` sub-field (keys mapped before searchable attributes do not)."""
    mappings = next(iter(client.get_mapping(index).values()), {}).get("mappings", {})
    properties = mappings.get("properties", {}).get("attributes", {}).get("properties", {})
    specs = {
        key: spec for key, spec in properties.items()
        if isinstance(spec, dict) and spec.get("type") in _FACET_TYPES
    }
    return AttributeMapping(
        types={key: spec["type"] for key, spec in specs.items()},
        text_keys=frozenset(
            key for key, spec in specs.items()
            if spec["type"] == "keyword" and spec.get("fields", {}).get("text", {}).get("type") == "text"
        ),
        current_text=mappings.get("_meta", {}).get("text_version", 1) >= TEXT_VERSION,
    )


def attribute_types(client: OpenSearchClient, index: str) -> dict[str, str]:
    """The mapped type of each attribute key the index has seen."""
    return dict(attribute_mapping(client, index).types)


def attribute_stats(
    client: OpenSearchClient, index: str, keys: Sequence[str]
) -> tuple[int, dict[str, AttributeStats]]:
    """The products in ``index``, and per text key how many have it, its distinct values and the commonest ones."""
    body: dict[str, object] = {"size": 0, "track_total_hits": True}
    if keys:
        body["aggs"] = {
            _agg_name(key): {
                "filter": {"exists": {"field": f"attributes.{key}"}},  # counts products, not list values
                "aggs": {
                    "values": {"cardinality": {"field": f"attributes.{key}"}},
                    "examples": {"terms": {
                        "field": f"attributes.{key}", "size": ATTRIBUTE_EXAMPLES,
                        "order": [{"_count": "desc"}, {"_key": "asc"}],
                    }},
                },
            }
            for key in keys
        }
    response = client.search(index, body)
    total = response.get("hits", {}).get("total", 0)
    found = response.get("aggregations") or {}
    stats = {}
    for key in keys:
        agg = found.get(_agg_name(key), {})
        stats[key] = AttributeStats(
            products=int(agg.get("doc_count", 0)),
            values=int(agg.get("values", {}).get("value", 0)),
            examples=tuple(str(bucket["key"]) for bucket in agg.get("examples", {}).get("buckets", [])),
        )
    return int(total.get("value", 0) if isinstance(total, dict) else total), stats


def fold(value: str) -> str:
    """``value`` as the ``lowercase`` normalizer stores it: each character on its own (``str.lower`` turns a Turkish
    capital dotted I into two characters and a Greek final sigma into another letter)."""
    return value.lower() if value.isascii() else "".join("i" if c == "\u0130" else c.lower() for c in value)


def _facet_field(key: str) -> str:
    return "brand.raw" if key == FACET_BRAND else f"attributes.{key}"


def _agg_name(key: str) -> str:
    return f"facet_{key}"


def disjunctive_keys(kinds: Mapping[str, str | None], filters: Mapping[str, object] | None) -> tuple[str, ...]:
    """Facet keys counted without their own filter: attribute keys that are also filtered and that the index has.

    ``brand`` is never one: it counts the brand field, while a filter named ``brand`` would be on an attribute.
    """
    return tuple(
        key for key, kind in kinds.items() if key in (filters or {}) and kind is not None and key != FACET_BRAND
    )


def _without(filters: Mapping[str, object] | None, key: str) -> dict[str, object]:
    return {k: v for k, v in (filters or {}).items() if k != key}


def facet_aggregations(
    kinds: Mapping[str, str | None], size: int, filters: Mapping[str, object] | None = None
) -> dict[str, object]:
    """OpenSearch ``aggs`` for the facets: ``terms`` for text and booleans, ``stats`` for numbers. Unknown keys get none.

    Brand asks for one more value, because products without a brand are indexed as an empty string, which is dropped.
    ``folded`` text is counted on its lowercase copy, with the spellings behind each value to label it.

    ``filters`` are the request's filters. The disjunctive keys' filters go in the search's ``post_filter`` (see
    ``_lexical``'s ``post_filter_keys``), so every aggregation is wrapped in a ``filter`` aggregation holding those clauses except the
    one on its own key; an aggregation left with no clause stays bare.
    """
    disjunctive = disjunctive_keys(kinds, filters)
    aggs: dict[str, object] = {}
    for key, kind in kinds.items():
        if kind in ("keyword", "boolean", "brand", "folded"):
            order = [{"_count": "desc"}, {"_key": "asc"}]
            count = size + (1 if key == FACET_BRAND else 0)
            agg: dict[str, object] = {"terms": {"field": _facet_field(key), "size": count, "order": order}}
            if kind == FACET_FOLDED:
                agg = {
                    "terms": {"field": "brand.lower" if key == FACET_BRAND else f"attributes.{key}.lower",
                              "size": count, "order": order},
                    "aggs": {_LABEL_AGG: {"terms": {"field": _facet_field(key), "size": _LABEL_SIZE, "order": order}}},
                }
        elif kind == "double":
            agg = {"stats": {"field": _facet_field(key)}}
        else:
            continue
        clauses = [_attribute_clause(k, (filters or {})[k]) for k in disjunctive if k != key]
        aggs[_agg_name(key)] = {"filter": {"bool": {"filter": clauses}}, "aggs": {"facet": agg}} if clauses else agg
    return aggs


def _ordered(counts: Mapping[str | bool, int], size: int) -> tuple[FacetValue, ...]:
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(FacetValue(value=value, count=count) for value, count in ranked[:size])


def _label(bucket: Mapping[str, Any]) -> str:
    """The commonest spelling of a folded value, or the lowercase value itself when none was read."""
    folded = str(bucket["key"])
    spelt = (str(each["key"]) for each in bucket.get(_LABEL_AGG, {}).get("buckets", []))
    return next((each for each in spelt if fold(each) == folded), folded)


def facets_from_aggregations(
    aggregations: Mapping[str, Any], kinds: Mapping[str, str | None], size: int
) -> dict[str, Facet]:
    """The facets in an OpenSearch response's ``aggregations``, in the order the keys were asked for."""
    facets: dict[str, Facet] = {}
    for key, kind in kinds.items():
        result = aggregations.get(_agg_name(key))
        if isinstance(result, Mapping) and "facet" in result:  # wrapped in a filter aggregation (disjunctive facets)
            result = result["facet"]
        if kind == "double":
            count = int(result.get("count", 0)) if isinstance(result, Mapping) else 0
            low, high = (result.get("min"), result.get("max")) if count else (None, None)  # type: ignore[union-attr]
            facets[key] = (
                Facet(type="range", min=float(low), max=float(high), count=count)
                if low is not None and high is not None else Facet(type="range")
            )
            continue
        counts: dict[str | bool, int] = {}
        buckets = result.get("buckets", []) if kind is not None and isinstance(result, Mapping) else []
        if kind == FACET_FOLDED:  # already in order: by count, then by the lowercase value
            facets[key] = Facet(values=tuple(
                FacetValue(value=_label(bucket), count=int(bucket.get("doc_count", 0)))
                for bucket in buckets if bucket.get("key")
            )[:size])
            continue
        for bucket in buckets:
            if kind == "boolean":
                raw = bucket.get("key_as_string", bucket.get("key"))
                value: str | bool = raw in (True, 1, "true", "1")
            else:
                value = str(bucket.get("key", ""))
                if not value:
                    continue
            counts[value] = counts.get(value, 0) + int(bucket.get("doc_count", 0))
        facets[key] = Facet(values=_ordered(counts, size))
    return facets


def facets_from_hits(hits: Sequence[ProductHit], kinds: Mapping[str, str | None], size: int) -> dict[str, Facet]:
    """The same facets computed here, for results ranked in Python (hybrid fusion, merchandising rules).

    Text is grouped ignoring case and labelled with its commonest spelling, as ``folded`` facets are; that needs
    nothing from the index, so it holds before a rebuild too. A list counts each distinct value once per product; a
    value of a type other than the mapped one is ignored.
    """
    facets: dict[str, Facet] = {}
    for key, kind in kinds.items():
        if kind is None:
            facets[key] = Facet()
            continue
        stored = [hit.brand if key == FACET_BRAND else hit.attributes.get(key) for hit in hits]
        if kind == "double":
            numbers = [
                float(v) for v in stored
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            ]
            facets[key] = (
                Facet(type="range", min=min(numbers), max=max(numbers), count=len(numbers))
                if numbers else Facet(type="range")
            )
            continue
        lists = [value if isinstance(value, list) else [value] for value in stored]
        if kind == "boolean":
            flags = Counter(item for items in lists for item in {i for i in items if isinstance(i, bool)})
            facets[key] = Facet(values=_ordered(flags, size))
            continue
        texts = [{i for i in items if isinstance(i, str) and i} for items in lists]
        spelled = Counter(item for items in texts for item in items)
        labels: dict[str, str] = {}
        for spelt, _ in sorted(spelled.items(), key=lambda item: (-item[1], item[0])):
            labels.setdefault(fold(spelt), spelt)
        counts = Counter(item for items in texts for item in {fold(i) for i in items})
        facets[key] = Facet(values=tuple(
            FacetValue(value=labels[str(each.value)], count=each.count) for each in _ordered(counts, size)
        ))
    return facets


# Numeric buckets --------------------------------------------------------------------------------------------------
# Counted by aggregations beside the facet's ``stats`` in the same request, over the same products: each sits in a
# ``filter`` aggregation with the same clauses as that key's own facet (every disjunctive filter but its own), so a
# category filter narrows the price buckets and a price filter does not. Self-contained: the facet functions above are
# unchanged and these add to what they return.

_BUCKET_AGG = "facet_buckets"  # the aggregation inside the key's ``filter`` wrapper


def _bucket_agg_name(key: str) -> str:
    return f"{_agg_name(key)}__buckets"


def _round(value: float) -> float:
    return round(value, 10)  # 0.1 * 3 is not 0.3 in floating point; bucket edges should read as typed


def _too_many(key: str, low: float, high: float, interval: float, needed: int) -> BucketLimitExceeded:
    return BucketLimitExceeded(
        f"'{key}' runs from {_round(low)} to {_round(high)}, so an interval of {interval:g} would make {needed} "
        f"buckets; at most {MAX_BUCKETS}. Use a larger interval or explicit edges."
    )


def numeric_bucket_specs(
    kinds: Mapping[str, str | None], buckets: Mapping[str, BucketSpec] | None
) -> dict[str, BucketSpec]:
    """The requested bucket specs that apply: only numeric (``double``) facets get buckets."""
    return {key: spec for key, spec in (buckets or {}).items() if kinds.get(key) == "double"}


def interval_bounds(
    run_stats: Callable[[dict[str, object]], dict[str, Any]],
    specs: Mapping[str, BucketSpec],
    kinds: Mapping[str, str | None],
    filters: Mapping[str, object] | None,
) -> dict[str, tuple[float, float] | None]:
    """The smallest and largest value of each interval key (None when no product has one), from a ``stats`` pass over
    the same products the key's facet counts (``run_stats`` runs the facet aggregations it is given, filtered as the
    search is); refuses a key whose interval would give more than ``MAX_BUCKETS`` buckets."""
    keys = [key for key, spec in specs.items() if spec.interval is not None]
    if not keys:
        return {}
    wanted = {_agg_name(key) for key in keys}
    found = run_stats({name: agg for name, agg in facet_aggregations(kinds, 1, filters).items() if name in wanted})
    parsed = facets_from_aggregations(found, {key: kinds[key] for key in keys}, 1)
    bounds: dict[str, tuple[float, float] | None] = {}
    for key in keys:
        stats = parsed[key]
        if not stats.count or stats.min is None or stats.max is None:
            bounds[key] = None
            continue
        interval = specs[key].interval or 0.0
        needed = interval_bucket_count(stats.min, stats.max, interval)
        if needed > MAX_BUCKETS:
            raise _too_many(key, stats.min, stats.max, interval, needed)
        bounds[key] = (stats.min, stats.max)
    return bounds


def bucket_aggregations(
    specs: Mapping[str, BucketSpec],
    bounds: Mapping[str, tuple[float, float] | None],
    kinds: Mapping[str, str | None],
    filters: Mapping[str, object] | None,
) -> dict[str, object]:
    """OpenSearch ``aggs`` for the buckets: ``range`` for edges, ``histogram`` (empty buckets kept, bounds from the
    values) for an interval; an interval key with no values gets none. Each is wrapped in a ``filter`` holding every
    disjunctive filter except the key's own (``match_all`` when there is none), always, so the response is unwrapped
    by name."""
    disjunctive = disjunctive_keys(kinds, filters)
    aggs: dict[str, object] = {}
    for key, spec in specs.items():
        field = _facet_field(key)
        if spec.interval is None:
            ranges: list[dict[str, float]] = [{"from": a, "to": b} for a, b in zip(spec.edges, spec.edges[1:])]
            ranges.append({"from": spec.edges[-1]})
            inner: dict[str, object] = {"range": {"field": field, "ranges": ranges}}
        elif (span := bounds.get(key)) is not None:
            inner = {"histogram": {
                "field": field, "interval": spec.interval, "min_doc_count": 0,
                "extended_bounds": {"min": span[0], "max": span[1]},
            }}
        else:
            continue
        clauses = [_attribute_clause(k, (filters or {})[k]) for k in disjunctive if k != key]
        aggs[_bucket_agg_name(key)] = {
            "filter": {"bool": {"filter": clauses}} if clauses else {"match_all": {}}, "aggs": {_BUCKET_AGG: inner},
        }
    return aggs


def with_buckets_from_aggregations(
    facets: Mapping[str, Facet], specs: Mapping[str, BucketSpec], aggregations: Mapping[str, Any]
) -> dict[str, Facet]:
    """``facets`` with ``buckets`` set on each key in ``specs``, read from an OpenSearch response's ``aggregations``."""
    out = dict(facets)
    for key, spec in specs.items():
        if key not in out:
            continue
        wrapper = aggregations.get(_bucket_agg_name(key))
        result = wrapper.get(_BUCKET_AGG) if isinstance(wrapper, Mapping) else None
        found = []
        for bucket in (result or {}).get("buckets", []):
            if spec.interval is None:
                start, end = bucket.get("from"), bucket.get("to")
            else:
                start = float(bucket["key"])
                end = start + spec.interval
            found.append(FacetBucket(
                start=_round(float(start)), end=None if end is None else _round(float(end)),
                count=int(bucket.get("doc_count", 0)),
            ))
        out[key] = replace(out[key], buckets=tuple(found))
    return out


def with_buckets_from_hits(
    facets: Mapping[str, Facet], hits: Sequence[ProductHit], specs: Mapping[str, BucketSpec]
) -> dict[str, Facet]:
    """The same buckets computed here, over ``hits``; refuses an interval over ``MAX_BUCKETS`` buckets. Callers pass
    each key the list its facet was counted over (``_ranked_facets``)."""
    out = dict(facets)
    for key, spec in specs.items():
        if key not in out:
            continue
        numbers = [
            float(v) for v in (hit.attributes.get(key) for hit in hits)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        ]
        found: list[FacetBucket] = []
        if spec.interval is None:
            bounds = [*spec.edges, None]
            for i, start in enumerate(spec.edges):
                end = bounds[i + 1]
                count = sum(1 for n in numbers if n >= start and (end is None or n < end))
                found.append(FacetBucket(start=start, end=end, count=count))
        elif numbers:
            width = spec.interval
            needed = interval_bucket_count(min(numbers), max(numbers), width)
            if needed > MAX_BUCKETS:
                raise _too_many(key, min(numbers), max(numbers), width, needed)
            first = math.floor(min(numbers) / width)
            counts = [0] * needed
            for n in numbers:
                counts[math.floor(n / width) - first] += 1
            found = [
                FacetBucket(start=_round((first + i) * width), end=_round((first + i + 1) * width), count=c)
                for i, c in enumerate(counts)
            ]
        out[key] = replace(out[key], buckets=tuple(found))
    return out


def _filter_clauses(locale: str | None, filters: Mapping[str, object] | None) -> list[dict[str, object]]:
    return ([{"term": {"locale": locale}}] if locale else []) + attribute_filters(filters)


def _filtered(query: dict[str, object], locale: str | None, filters: Mapping[str, object] | None) -> dict[str, object]:
    clauses = _filter_clauses(locale, filters)
    return {"bool": {"must": [query], "filter": clauses}} if clauses else query


def _keyword_query(
    texts: Sequence[str], fields: Sequence[str], match: str, boosts: Sequence[Mapping[str, object]]
) -> dict[str, object]:
    """The query and its synonym variants as alternatives: a product matches if any does, and scores as its best one.

    Ranking adds up the fields, weighted, and favours products with every word. ``match`` ``all`` also requires most
    words (``MIN_SHOULD_MATCH``) somewhere in the product; ``boosts`` only reorder.
    """
    unweighted = [f.split("^")[0] for f in fields]

    def alternative(query: str) -> dict[str, object]:
        def across(rule: Mapping[str, str]) -> dict[str, object]:
            return {"multi_match": {"query": query, "fields": unweighted, "type": "cross_fields", **rule}}

        every = {"constant_score": {"filter": across({"operator": "and"}), "boost": ALL_WORDS_BOOST}}
        clause: dict[str, object] = {
            "must": [{"multi_match": {"query": query, "fields": list(fields), "type": "most_fields", "operator": "or"}}],
            "should": [every, *boosts],
        }
        if match == "all":
            clause["filter"] = [across({"minimum_should_match": MIN_SHOULD_MATCH})]
        return {"bool": clause}

    alternatives = [alternative(text) for text in texts]
    return alternatives[0] if len(alternatives) == 1 else {"dis_max": {"queries": alternatives}}


def correct_query(
    client: OpenSearchClient, index: str, query: str, *, locale: str | None = None, searchable: Sequence[str] = (),
    keep: Collection[str] = (),
) -> str | None:
    """``query`` with its misspelled words replaced, or None when there is nothing to correct.

    One small request counts the products holding each word and lists the catalogue's words one edit away (the first
    letter must be right). Only for a word in no product, a second one counts how often each candidate occurs together
    with the words that are known. ``keep`` holds words never to replace.
    """
    checked = spelling.checkable(query, keep)
    if not checked:
        return None
    fields = [f.split("^")[0] for f in SEARCH_FIELDS] + [f"attributes.{key}.text" for key in searchable]

    def holds(text: str, **rule: str) -> dict[str, object]:
        return {"multi_match": {"query": text, "fields": fields, "type": "cross_fields", **rule}}

    def counts(clauses: Mapping[str, object], **more: object) -> tuple[dict[str, int], dict[str, Any]]:
        response = client.search(index, {
            "size": 0, "track_total_hits": False, "aggs": {"words": {"filters": {"filters": dict(clauses)}}}, **more,
        })
        buckets = response.get("aggregations", {}).get("words", {}).get("buckets", {})
        return {word: int(bucket["doc_count"]) for word, bucket in buckets.items()}, response.get("suggest", {})

    # The standard analyzer looks up the words as typed; product_text would also look up their stems.
    suggest = {
        field: {"term": {"field": field, "analyzer": "standard", "suggest_mode": "always", "sort": "frequency",
                         "size": 10, "max_edits": 1, "prefix_length": 1, "min_word_length": spelling.MIN_LENGTH}}
        for field in fields
    }
    known, found = counts({word: holds(word) for word in checked}, suggest={"text": " ".join(checked), **suggest})
    unknown = [word for word in checked if known.get(word) == 0]
    candidates: dict[str, dict[str, int]] = {word: {} for word in unknown}
    for entries in found.values():
        for entry in entries:
            seen = candidates.get(entry["text"])
            if seen is None:
                continue
            freqs = {option["text"]: int(option["freq"]) for option in entry["options"] if option["text"].isalpha()}
            for option, freq in freqs.items():
                # A field also indexes stems: "shelve", never seen there without "shelves", is not a word it holds.
                if freqs.get(f"{option}s") != freq:
                    seen[option] = max(seen.get(option, 0), freq)
    top = {word: sorted(seen, key=lambda w: (-seen[w], w))[:MAX_CANDIDATES] for word, seen in candidates.items() if seen}
    if not top:
        return None
    rest = " ".join(word for word in spelling.words(query) if word not in unknown)
    beside: list[dict[str, object]] = [holds(rest, minimum_should_match=MIN_SHOULD_MATCH)] if rest else []
    if locale:
        beside.append({"term": {"locale": locale}})
    together, _ = counts({
        f"{word} {option}": {"bool": {"filter": [holds(option), *beside]}} for word in top for option in top[word]
    })
    chosen = {
        word: spelling.choose({option: together.get(f"{word} {option}", 0) for option in options})
        for word, options in top.items()
    }
    corrections = {word: option for word, option in chosen.items() if option is not None}
    return spelling.replace(query, corrections) if corrections else None


def _total(response: Mapping[str, Any]) -> int:
    total = response.get("hits", {}).get("total", 0)
    return int(total.get("value", 0) if isinstance(total, dict) else total)


def _lexical_body(
    texts: Sequence[str],
    rule: str,
    *,
    offset: int,
    size: int,
    locale: str | None,
    filters: Mapping[str, object] | None,
    aggs: Mapping[str, object] | None = None,
    post_filter_keys: Sequence[str] = (),
    searchable: Sequence[str] = (),
    boosts: Sequence[Mapping[str, object]] = (),
    source: Sequence[str] | None,
) -> dict[str, object]:
    """The keyword search request for one word ``rule`` (see ``_lexical``)."""
    filters = filters or {}
    query_filters = {k: v for k, v in filters.items() if k not in post_filter_keys}
    post_clauses = [_attribute_clause(k, filters[k]) for k in post_filter_keys if k in filters]
    body: dict[str, object] = {
        "from": offset,
        "size": size,
        "track_total_hits": True,
        **_returned(source),
        "query": _filtered(_keyword_query(texts, _search_fields(searchable), rule, boosts), locale, query_filters),
        "sort": ["_score", {"product_id": "asc"}],
    }
    if post_clauses:
        body["post_filter"] = post_clauses[0] if len(post_clauses) == 1 else {"bool": {"filter": post_clauses}}
    if aggs:
        body["aggs"] = dict(aggs)
    return body


def _search_fields(searchable: Sequence[str]) -> list[str]:
    return [*SEARCH_FIELDS, *(f"attributes.{key}.text^{ATTRIBUTE_SEARCH_WEIGHT}" for key in searchable)]


def _texts(text: str, variants: Sequence[str]) -> tuple[str, ...]:
    return (text, *variants[:MAX_VARIANTS])


def _lexical(
    client: OpenSearchClient,
    text: str,
    *,
    offset: int,
    size: int,
    locale: str | None,
    index: str,
    variants: Sequence[str] = (),
    filters: Mapping[str, object] | None = None,
    aggs: Mapping[str, object] | None = None,
    post_filter_keys: Sequence[str] = (),
    match: str | None = None,
    searchable: Sequence[str] = (),
    boosts: Sequence[Mapping[str, object]] = (),
    source: Sequence[str] | None = tuple(_DISPLAY_FIELDS),
) -> tuple[int, list[dict[str, Any]], str, dict[str, Any]]:
    """Most words must match; any word counts when that finds too few products. Returns total, hits, match.

    ``variants`` are synonym rewrites of the query: a product matching the query or any variant counts, with the same
    word rule applied to each. ``total`` counts all pages, so every page is decided alike. ``aggs`` are returned (as
    ``aggregations``) from the run that produced the hits.

    Whether to widen is decided without ``filters``, so narrowing by one never switches the rule and can never raise
    the count; the extra count request is made only when the filtered results are too few to settle it. A query
    without spaces (Japanese, say) is one word here and never widens: the strict rule already lets a quarter of its
    character pairs be missing, and any single pair would match almost anything.

    The filters on ``post_filter_keys`` go in ``post_filter``: they still bound the hits and ``total`` but not the
    ``aggs``, which apply them themselves (disjunctive facets). ``match`` (``all`` or ``any``) fixes the word rule
    instead of deciding it, so every request of one search uses the same rule.
    """
    texts = _texts(text, variants)

    def run(rule: str) -> tuple[int, list[dict[str, Any]], dict[str, Any]]:
        response = client.search(index, _lexical_body(
            texts, rule, offset=offset, size=size, locale=locale, filters=filters, aggs=aggs,
            post_filter_keys=post_filter_keys, searchable=searchable, boosts=boosts, source=source,
        ))
        return (
            _total(response),
            list(response.get("hits", {}).get("hits", [])),
            dict(response.get("aggregations") or {}),
        )

    if match is None:
        total, hits, found = run("all")
        if total >= WIDEN_BELOW or len(text.split()) < 2:
            return total, hits, "all", found
        if filters:
            unfiltered = {
                "size": 0, "track_total_hits": True,
                "query": _filtered(_keyword_query(texts, _search_fields(searchable), "all", ()), locale, None),
            }
            if _total(client.search(index, unfiltered)) >= WIDEN_BELOW:
                return total, hits, "all", found
        match = "any"
    total, hits, found = run(match)
    return total, hits, match, found


def _understand(
    client: OpenSearchClient,
    text: str,
    *,
    locale: str | None,
    index: str,
    variants: Sequence[str],
    searchable: Sequence[str],
) -> tuple[str | None, list[dict[str, object]], Understanding | None]:
    """One request for the top products' types, without the shopper's filters. Returns the word rule it settled (None
    if nothing was asked, so the search decides), the boost clauses and what was understood."""
    key = type_attribute(searchable)
    if key is None:
        return None, [], None
    _, hits, match, _ = _lexical(
        client, text, offset=0, size=VOTE_DEPTH, locale=locale, index=index, variants=variants,
        searchable=searchable, source=[f"attributes.{key}"],
    )
    understood = understand(text, key, [hit.get("_source", {}).get("attributes", {}).get(key) for hit in hits])
    boosts: list[dict[str, object]] = [] if understood is None else [
        {"constant_score": {"filter": {"term": {f"attributes.{key}": t.value}}, "boost": TYPE_BOOST * t.share}}
        for t in understood.types
    ]
    return match, boosts, understood


def search_page(
    client: OpenSearchClient,
    query: str,
    *,
    page: int = 1,
    page_size: int = 10,
    locale: str | None = None,
    index: str = DEFAULT_PRODUCT_INDEX,
    variants: Sequence[str] = (),
    rerank: Rerank | None = None,
    filters: Mapping[str, object] | None = None,
    facets: Mapping[str, str | None] | None = None,
    facet_size: int = 10,
    buckets: Mapping[str, BucketSpec] | None = None,
    searchable: Sequence[str] = (),
    hidden: Sequence[str] = (),
    pinned: Sequence[str] = (),
) -> ProductPage:
    """One page of ranked products with display fields. Raises ``OpenSearchError`` if the cluster fails.

    ``total`` counts every match. With ``rerank`` the top ``HYBRID_DEPTH`` are reranked here and the other matches
    follow them in keyword order (``_with_the_rest``); ``hidden`` and ``pinned`` name the products it takes out and
    puts in, which must stay out of, or count among, the others too.

    ``facets`` maps each requested key to its kind (see ``facet_kinds``). They count the set ``total`` counts:
    OpenSearch aggregations over every match. A filtered key's own facet is disjunctive (see ``disjunctive_keys``):
    counted with every filter but its own, by moving it to a ``post_filter``. ``buckets`` adds bucket counts to numeric facets (see ``SearchEngine.search``); they count exactly what the key's facet counts.
    """
    text = query.strip()
    offset = (page - 1) * page_size
    if not text or page < 1 or page_size < 1 or offset + page_size > MAX_WINDOW:
        return ProductPage(total=0, hits=())
    match, boosts, understood = _understand(
        client, text, locale=locale, index=index, variants=variants, searchable=searchable
    )
    if rerank is None:
        disjunctive = disjunctive_keys(facets, filters) if facets else ()
        aggs = facet_aggregations(facets, facet_size, filters) if facets else {}
        specs = numeric_bucket_specs(facets, buckets) if facets else {}
        if specs:
            def run_stats(stats: dict[str, object]) -> dict[str, Any]:
                nonlocal match  # the first request settles the word rule for the ones after it
                _, _, match, found = _lexical(
                    client, text, offset=0, size=0, locale=locale, index=index, variants=variants, filters=filters,
                    aggs=stats, post_filter_keys=disjunctive, match=match, searchable=searchable,
                )
                return found

            bounds = interval_bounds(run_stats, specs, facets, filters)
            aggs.update(bucket_aggregations(specs, bounds, facets, filters))
        total, hits, match, aggregations = _lexical(
            client, text, offset=offset, size=page_size, locale=locale, index=index, variants=variants,
            filters=filters, aggs=aggs or None, post_filter_keys=disjunctive, match=match, searchable=searchable,
            boosts=boosts,
        )
        found = facets_from_aggregations(aggregations, facets, facet_size) if facets else {}
        return ProductPage(
            total=total, hits=tuple(_hit(hit, float(hit.get("_score") or 0.0)) for hit in hits), match=match,
            understood=understood, facets=with_buckets_from_aggregations(found, specs, aggregations) if specs else found,
        )

    matches, top, match, _ = _lexical(
        client, text, offset=0, size=HYBRID_DEPTH, locale=locale, index=index, variants=variants, filters=filters,
        match=match, searchable=searchable, boosts=boosts, source=_RULE_FIELDS,
    )
    ranked = rerank([_hit(hit, float(hit.get("_score") or 0.0)) for hit in top])
    total, page_hits, counted = _with_the_rest(
        client, index, ranked, _keyword_query(_texts(text, variants), _search_fields(searchable), match, boosts),
        more=matches > len(top), offset=offset, page_size=page_size, locale=locale, filters=filters, kinds=facets,
        size=facet_size, buckets=buckets, hidden=hidden, also=pinned,
    )
    return ProductPage(total=total, hits=page_hits, match=match, understood=understood, facets=counted)


def _with_the_rest(
    client: OpenSearchClient,
    index: str,
    ranked: Sequence[ProductHit],
    keyword: dict[str, object],
    *,
    more: bool,
    offset: int,
    page_size: int,
    locale: str | None,
    filters: Mapping[str, object] | None,
    kinds: Mapping[str, str | None] | None,
    size: int,
    buckets: Mapping[str, BucketSpec] | None,
    hidden: Sequence[str],
    also: Collection[str] = (),
    score: Callable[[int, float], float] = lambda _place, score: score,
) -> tuple[int, tuple[ProductHit, ...], dict[str, Facet]]:
    """The total, page and facets of a search whose first products, ``ranked``, were ordered here. The other products
    the ``keyword`` query matches follow them in keyword order, so nothing a shopper can reach is left uncounted.

    ``ranked`` need not carry texts: the ones on the page are read here, beside the counting request.

    One request answers all three. It matches every keyword match and the products only ``ranked`` or ``also`` has
    (found by their vectors, or pinned), without the ``hidden`` ones; its hits leave out ``ranked``. Facet filters are
    applied after the aggregations, as in a plain keyword search. ``more`` says there are keyword matches past the
    ones that were ranked; without them, or facets, no request is needed. ``score`` gives a following product's score
    from its place after ``ranked`` (from 1) and its keyword score.

    The ranked products are known by then, so when only this request fails and the page does not need it, the search
    still answers, counting ``ranked`` alone; only the error's type is logged.
    """
    page = ranked[offset : offset + page_size]

    def in_full(found: Mapping[str, ProductHit]) -> tuple[ProductHit, ...]:  # one deleted meanwhile is left out
        return tuple(replace(found[h.product_id], score=h.score) for h in page if h.product_id in found)

    page_ids = [hit.product_id for hit in page]
    if not kinds and not more:
        return len(ranked), in_full(fetch_products(client, index, page_ids)), {}
    kinds = kinds or {}
    disjunctive = disjunctive_keys(kinds, filters)
    filters = filters or {}
    shown = [hit.product_id for hit in ranked]
    extra = sorted({*shown, *also})
    either: list[dict[str, object]] = [keyword]
    if extra:
        either.append({"constant_score": {"filter": {"ids": {"values": extra}}, "boost": 0}})
    clauses = _filter_clauses(locale, {k: v for k, v in filters.items() if k not in disjunctive})
    query = {"bool": {
        "must": [{"bool": {"should": either, "minimum_should_match": 1}}],
        "filter": clauses,
        "must_not": [{"ids": {"values": list(hidden)}}] if hidden else [],
    }}
    missing = page_size - len(page) if more else 0
    first = max(0, offset - len(ranked))

    def body(aggs: Mapping[str, object], count: int) -> dict[str, object]:
        return {
            "from": first if count else 0, "size": count, "track_total_hits": True, "_source": _DISPLAY_FIELDS,
            "query": query,
            "post_filter": {"bool": {
                "filter": [_attribute_clause(k, filters[k]) for k in disjunctive],
                "must_not": [{"ids": {"values": shown}}],
            }},
            "sort": ["_score", {"product_id": "asc"}],
            **({"aggs": dict(aggs)} if aggs else {}),
        }

    specs = numeric_bucket_specs(kinds, buckets)
    try:
        aggs = facet_aggregations(kinds, size, filters)
        if specs:
            bounds = interval_bounds(
                lambda stats: client.search(index, body(stats, 0)).get("aggregations") or {}, specs, kinds, filters
            )
            aggs.update(bucket_aggregations(specs, bounds, kinds, filters))
        response, *read = client.search_many(
            index, [body(aggs, missing), *([_products_body(page_ids)] if page_ids else [])]
        )
        if isinstance(response, EngineError):
            raise response
    except BucketLimitExceeded:
        raise
    except EngineError as exc:
        if missing:
            raise
        logger.warning("counting every match failed, counting the ranked results instead: %s", type(exc).__name__)
        known = fetch_products(client, index, shown if kinds else page_ids)
        counted = [known[pid] for pid in shown if pid in known]
        return len(ranked), in_full(known), with_buckets_from_hits(
            facets_from_hits(counted, kinds, size), counted, specs
        )
    for answer in read:
        if isinstance(answer, EngineError):
            raise answer
    top = in_full(_by_id(read[0])) if read else ()
    found = response.get("aggregations") or {}
    rest = tuple(
        _hit(hit, score(first + place, float(hit.get("_score") or 0.0)))
        for place, hit in enumerate(response.get("hits", {}).get("hits", []), start=1)
    )
    facets = facets_from_aggregations(found, kinds, size)
    return (
        len(ranked) + _total(response), top + rest,
        with_buckets_from_aggregations(facets, specs, found) if specs else facets,
    )


def fetch_products(
    client: OpenSearchClient,
    index: str,
    product_ids: Sequence[str],
    locale: str | None = None,
    filters: Mapping[str, object] | None = None,
) -> dict[str, ProductHit]:
    """Display fields for specific products (pinned ones), in any order; missing IDs, and products outside the
    locale or failing the attribute filters, are left out."""
    if not product_ids:
        return {}
    return _by_id(client.search(index, _products_body(product_ids, locale, filters)))


def _products_body(
    product_ids: Sequence[str], locale: str | None = None, filters: Mapping[str, object] | None = None
) -> dict[str, object]:
    return {
        "size": len(product_ids),
        "_source": _DISPLAY_FIELDS,
        "query": _filtered({"ids": {"values": list(product_ids)}}, locale, filters),
    }


def _by_id(response: Mapping[str, Any]) -> dict[str, ProductHit]:
    hits = [_hit(hit, 0.0) for hit in response.get("hits", {}).get("hits", [])]
    return {hit.product_id: hit for hit in hits}


_SUGGEST_AGG_ORDER = [{"_count": "desc"}, {"_key": "asc"}]
_SUGGEST_AGG_SIZE = 20
CATEGORY_FIELD = "attributes.category"


def _starts_a_word(value: str, typed: str) -> bool:
    folded = normalize_query(value)
    return folded.startswith(typed) or f" {typed}" in folded


def suggest_products(
    client: OpenSearchClient,
    index: str,
    text: str,
    *,
    size: int,
    locale: str | None = None,
    hidden: Sequence[str] = (),
    category: bool = False,
) -> SuggestPage:
    """Products whose title or brand has a word starting with ``text`` (every earlier word must match whole), plus,
    when ``category`` (``attributes.category`` is a mapped keyword), products in a category starting with it. One
    search; raises ``OpenSearchError`` if the cluster fails. ``hidden`` product IDs are never returned."""
    typed = normalize_query(text)
    if not typed:
        return SuggestPage()
    should: list[dict[str, object]] = [
        {"multi_match": {"query": typed, "type": "bool_prefix", "fields": ["title", "brand"], "operator": "and"}}
    ]
    if category:
        should.append({"prefix": {CATEGORY_FIELD: {"value": typed, "case_insensitive": True}}})
    bool_query: dict[str, object] = {"should": should, "minimum_should_match": 1}
    if locale:
        bool_query["filter"] = [{"term": {"locale": locale}}]
    if hidden:
        bool_query["must_not"] = [{"ids": {"values": list(hidden)}}]
    aggs: dict[str, object] = {
        "brands": {"terms": {"field": "brand.raw", "size": _SUGGEST_AGG_SIZE, "order": _SUGGEST_AGG_ORDER}}
    }
    if category:
        aggs["categories"] = {
            "terms": {"field": CATEGORY_FIELD, "size": _SUGGEST_AGG_SIZE, "order": _SUGGEST_AGG_ORDER}
        }
    body: dict[str, object] = {
        "size": size,
        "_source": ["product_id", "title", "brand"],
        "query": {"bool": bool_query},
        "sort": ["_score", {"product_id": "asc"}],
        "aggs": aggs,
    }
    response = client.search(index, body)
    hits = response.get("hits", {}).get("hits", [])
    aggregations = response.get("aggregations") or {}

    def values(name: str) -> tuple[str, ...]:
        buckets = (aggregations.get(name) or {}).get("buckets", [])
        keys = [str(bucket["key"]) for bucket in buckets]
        return tuple(key for key in keys if key.strip() and _starts_a_word(key, typed))

    return SuggestPage(
        products=tuple(
            SuggestedProduct(
                product_id=str(hit.get("_source", {}).get("product_id") or hit["_id"]),
                title=str(hit.get("_source", {}).get("title", "")),
                brand=str(hit.get("_source", {}).get("brand", "")),
            )
            for hit in hits
        ),
        brands=values("brands"),
        categories=values("categories") if category else (),
    )


def vector_query(
    vector: Sequence[float],
    k: int,
    *,
    profile: VectorProfile = DEFAULT_VECTOR_PROFILE,
    locale: str | None = None,
    filters: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """The nearest ``k`` products. Every profile scores (1 + cosine) / 2, checked on OpenSearch 3.10."""
    clauses = _filter_clauses(locale, filters)
    if profile == "exact":
        script = {
            "source": "knn_score",
            "lang": "knn",
            "params": {"field": "embedding", "query_value": list(vector), "space_type": "cosinesimil"},
        }
        base: dict[str, object] = {"bool": {"filter": clauses}} if clauses else {"match_all": {}}
        return {"script_score": {"query": base, "script": script}}
    knn: dict[str, object] = {"vector": list(vector), "k": k}
    if clauses:
        # Filtering inside the ANN request keeps the neighbours in the locale and filters rather than trimming after.
        knn["filter"] = clauses[0] if len(clauses) == 1 else {"bool": {"filter": clauses}}
    return {"knn": {"embedding": knn}}


def hybrid_search_page(
    client: OpenSearchClient,
    query: str,
    vector: Sequence[float],
    *,
    vector_weight: float,
    profile: VectorProfile = DEFAULT_VECTOR_PROFILE,
    page: int = 1,
    page_size: int = 10,
    locale: str | None = None,
    index: str = DEFAULT_PRODUCT_INDEX,
    variants: Sequence[str] = (),
    rerank: Rerank | None = None,
    filters: Mapping[str, object] | None = None,
    facets: Mapping[str, str | None] | None = None,
    facet_size: int = 10,
    buckets: Mapping[str, BucketSpec] | None = None,
    searchable: Sequence[str] = (),
    hidden: Sequence[str] = (),
    pinned: Sequence[str] = (),
) -> ProductPage:
    """Keyword and vector results fused by weighted reciprocal rank fusion, optionally reranked, then paged.

    Synonym ``variants`` widen the keyword side only; the vector side embeds the query as typed.

    Each side contributes its top ``HYBRID_DEPTH`` to the fused list. The other keyword matches follow it in keyword
    order, and ``total`` and the facets count both (``_with_the_rest``). A product found only by the vector side still ranks: that is how a query finds products that
    share its meaning but not its words. The score is the fused score, not a BM25 score.

    A filtered key's own facet is counted without that filter on both sides. ``hidden`` and ``pinned`` are as in
    ``search_page``.
    """
    text = query.strip()
    offset = (page - 1) * page_size
    if not text or page < 1 or page_size < 1 or offset + page_size > MAX_WINDOW:
        return ProductPage(total=0, hits=(), retrieval="hybrid")

    rule, boosts, understood = _understand(
        client, text, locale=locale, index=index, variants=variants, searchable=searchable
    )

    needed = None if rerank is None else _RULE_FIELDS

    def nearest(only: Mapping[str, object] | None, source: Sequence[str] | None) -> dict[str, object]:
        return {
            "size": HYBRID_DEPTH, **_returned(source),
            "query": vector_query(vector, HYBRID_DEPTH, profile=profile, locale=locale, filters=only),
        }

    def close(response: Mapping[str, Any]) -> list[dict[str, Any]]:
        hits = response.get("hits", {}).get("hits", [])
        return [hit for hit in hits if float(hit.get("_score") or 0.0) >= MIN_VECTOR_SCORE]

    matches, lexical, match, _ = _lexical(
        client, text, offset=0, size=HYBRID_DEPTH, locale=locale, index=index, variants=variants, filters=filters,
        match=rule, searchable=searchable, boosts=boosts, source=needed,
    )
    dense = close(client.search(index, nearest(filters, needed)))
    scores: dict[str, float] = {}
    sources: dict[str, dict[str, Any]] = {}
    for weight, hits in ((1.0, lexical), (vector_weight, dense)):
        for rank, hit in enumerate(hits, start=1):
            product_id = _product_id(hit)
            scores[product_id] = scores.get(product_id, 0.0) + weight / (RRF_K + rank)
            sources.setdefault(product_id, hit)
    fused = sorted(scores, key=lambda product_id: (-scores[product_id], product_id))
    ranked = [_hit(sources[pid], round(scores[pid], 8)) for pid in fused]
    if rerank is not None:
        ranked = rerank(ranked)

    # A filtered key is counted without its filter, which also changes which products are nearest.
    also = set(pinned)
    keys = disjunctive_keys(facets or {}, filters)
    answers: Sequence[dict[str, Any] | EngineError] = ()
    if keys:
        try:
            answers = client.search_many(index, [nearest(_without(filters, key), None) for key in keys])
        except EngineError as exc:
            answers = [exc]
    for found in answers:
        if isinstance(found, EngineError):
            logger.warning("vector search for a filter's counts failed, leaving it out: %s", type(found).__name__)
        else:
            also.update(_product_id(hit) for hit in close(found))

    total, page_hits, counted = _with_the_rest(
        client, index, ranked, _keyword_query(_texts(text, variants), _search_fields(searchable), match, boosts),
        more=matches > len(lexical), offset=offset, page_size=page_size, locale=locale, filters=filters, kinds=facets,
        size=facet_size, buckets=buckets, hidden=hidden, also=also,
        score=lambda place, _: round(1 / (RRF_K + HYBRID_DEPTH + place), 8),  # as fusion scores a keyword match
    )
    return ProductPage(
        total=total, hits=page_hits, match=match, retrieval="hybrid", understood=understood, facets=counted,
    )


def read_subset_records(subset_dir: Path) -> tuple[list[ProductRecord], int]:
    """Verify the subset against its manifest, then return its records and the expected count."""
    records, expected = stream_subset_records(subset_dir)
    return list(records), expected


def stream_subset_records(subset_dir: Path) -> tuple[Iterator[ProductRecord], int]:
    """Verify the subset, then return a one-pass iterator over its records (bounded memory) and the expected count."""
    manifest = verify_subset(subset_dir)

    def records() -> Iterator[ProductRecord]:
        with (subset_dir / "products.jsonl").open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield ProductRecord.model_validate_json(line)

    return records(), manifest.selected


def client_from_env() -> OpenSearchClient | None:
    settings = settings_from_env()
    if not settings.opensearch_url:
        return None
    return OpenSearchClient(
        settings.opensearch_url,
        username=settings.opensearch_username,
        password=settings.opensearch_password,
        verify_tls=settings.opensearch_verify_tls,
        timeout=max(settings.request_timeout_seconds, 30.0),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.opensearch.products")
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("load", help="verify a subset and index it")
    load.add_argument("--subset", type=Path, required=True)
    load.add_argument("--index", default=DEFAULT_PRODUCT_INDEX)
    args = parser.parse_args(argv)
    client = client_from_env()
    if client is None:
        print("DISCOVERY_OPENSEARCH_URL is not set", file=sys.stderr)
        return 2
    try:
        records, expected = stream_subset_records(args.subset)
        evidence = load_products(client, records, args.index)
        result = reconcile(client, expected, args.index)
    except (IngestError, OpenSearchError) as exc:
        print(f"product load failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"index={args.index} received={evidence.received} accepted={evidence.accepted} "
        f"failed={len(evidence.failed)} indexed={result.indexed} expected={result.expected}"
    )
    return 0 if not evidence.failed and result.in_sync else 1


if __name__ == "__main__":
    raise SystemExit(main())
