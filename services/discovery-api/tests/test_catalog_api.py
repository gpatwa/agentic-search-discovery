"""Self-serve catalogue API against an in-process fake cluster: sign-up, load, search, delete, isolation, hybrid."""

from __future__ import annotations

import fnmatch
import json
import math
import threading
import time
from collections import Counter
from concurrent.futures import Executor, Future

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.analytics import QueryLog
from app.embedding.azure_openai import EmbeddingError
from app.engine.opensearch import OpenSearchEngine
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import fold
from app.routes import catalog
from app.routes.rebuild_runner import RebuildRunner
from app.security import public_keys, rate_limit

# Words with the same meaning share a dimension, so the fake model finds "couch" for "sofa" with no shared word.
_CONCEPTS = {"sofa": 0, "couch": 0, "shoes": 1, "sneakers": 1, "running": 2, "chair": 3, "red": 4, "blue": 5}


class FakeEmbedder:
    model_version = "fake-model-d8"
    dimensions = 8

    def __init__(self) -> None:
        self.fail = False
        self.documents_embedded = 0

    def embed(self, text: str) -> tuple[float, ...]:
        if self.fail:
            raise EmbeddingError("model server down")
        vector = [0.0] * self.dimensions
        for word in text.lower().split():
            vector[_CONCEPTS.get(word, 6 + len(word) % 2)] += 1.0
        norm = math.sqrt(sum(v * v for v in vector))
        return tuple(v / norm for v in vector)

    def embed_documents(self, texts: list[str]) -> list[tuple[float, ...]]:
        self.documents_embedded += len(texts)
        return [self.embed(text) for text in texts]


def is_spelling(body: dict) -> bool:
    """One of the requests that check a query's spelling, not a search."""
    return "filters" in body.get("aggs", {}).get("words", {})


def is_search(request: httpx.Request) -> bool:
    """A search request other than a spelling check, for tests that count or read what a search sends."""
    return request.url.path.endswith("/_search") and not is_spelling(json.loads(request.content))


def searches(request: httpx.Request) -> list[dict]:
    """The search bodies in a request, one or several (``_msearch``), without spelling checks."""
    if request.url.path.endswith("/_msearch"):
        return [json.loads(line) for line in request.content.decode().splitlines()[1::2]]
    return [json.loads(request.content)] if is_search(request) else []


def _spelling(docs: dict[str, dict], body: dict) -> dict:
    """Products per word or candidate, and the catalogue's words one edit from a checked one."""
    def held(doc: dict, fields: list[str]) -> set[str]:
        values = [doc.get("attributes", {}).get(f.split(".")[1], "") if "." in f else doc.get(f, "") for f in fields]
        return {w for v in values for text in (v if isinstance(v, list) else [v]) for w in str(text).lower().split()}

    def fold(words: set[str]) -> set[str]:
        return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words}

    def holds(doc: dict, clause: dict) -> bool:
        if "bool" in clause:
            return all(holds(doc, c) for c in clause["bool"]["filter"])
        if "term" in clause:
            return doc.get("locale") == clause["term"]["locale"]
        args = clause["multi_match"]
        wanted = fold(set(args["query"].split()))
        need = len(wanted) if len(wanted) < 3 else int(len(wanted) * 0.75)
        return len(wanted & fold(held(doc, args["fields"]))) >= need

    def one_edit(a: str, b: str) -> bool:
        cuts = [(a[:i], a[i:]) for i in range(1, len(a) + 1)]
        letters = set(b)
        return a != b and b in (
            {x + y[1:] for x, y in cuts} | {x + c + y for x, y in cuts for c in letters}
            | {x + c + y[1:] for x, y in cuts for c in letters} | {x + y[1:2] + y[:1] + y[2:] for x, y in cuts}
        )

    clauses = body["aggs"]["words"]["filters"]["filters"]
    found: dict = {"aggregations": {"words": {"buckets": {
        name: {"doc_count": sum(holds(doc, clause) for doc in docs.values())} for name, clause in clauses.items()
    }}}}
    if "suggest" in body:
        typed = body["suggest"]["text"].split()
        found["suggest"] = {}
        for field in (f for f in body["suggest"] if f != "text"):
            count = Counter(w for doc in docs.values() for w in held(doc, [field]))
            found["suggest"][field] = [
                {"text": t, "options": [{"text": w, "freq": n} for w, n in sorted(count.items()) if one_edit(t, w)]}
                for t in typed
            ]
    return found


class FakeCluster:
    """Per-index documents behind optional aliases. Keyword search matches query words in the title and searched
    attributes, ranked by how many match (``_score``); ``knn`` and the ``exact`` profile's ``knn_score`` script rank by cosine similarity, reported as
    OpenSearch does: (1 + cosine) / 2. Supports the alias, reindex and paging calls a rebuild makes."""

    def __init__(self) -> None:
        self.indexes: dict[str, dict[str, dict]] = {}
        self.mappings: dict[str, dict] = {}
        self.aliases: dict[str, str] = {}
        self.fail = False
        self.fail_reindex = False  # starting a reindex is refused
        self.fail_task = False  # a started reindex task ends with a failure
        self.task_running_polls = 0  # task polls that report "still running" before the task completes
        self.tasks: dict[str, dict] = {}
        self.task_polls: dict[str, int] = {}
        self.task_poll_failures = 0  # the next N task polls answer 503
        self.hold_tasks = False  # tasks report "still running" until this is cleared or they are cancelled
        self.task_polled = threading.Event()
        self.cancelled_tasks: list[str] = []
        self.created: dict[str, float] = {}  # per index: when it was created (epoch seconds); tests may change it
        self.put_mappings: list[tuple[str, dict]] = []  # PUT /{index}/_mapping calls, as (index, body)
        self.busy_products: set[str] = set()  # updates to these lose every version race
        self.attribute_types: dict[str, dict[str, str]] = {}  # per index: the type each attribute key was fixed to
        self.text_keys: dict[str, set[str]] = {}  # per index: keys the dynamic template gave a ``.text`` sub-field

    def resolve(self, name: str) -> str:
        return self.aliases.get(name, name)

    def docs(self, name: str) -> dict[str, dict]:
        return self.indexes[self.resolve(name)]

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: C901 - one branch per endpoint
        if self.fail:
            return httpx.Response(503)
        parts = request.url.path.strip("/").split("/")
        body = json.loads(request.content) if request.content and parts[-1] not in ("_bulk", "_msearch") else {}
        if request.method == "HEAD":
            return httpx.Response(200 if self.resolve(parts[0]) in self.indexes else 404)
        if request.method == "PUT" and parts[-1] == "_mapping":
            concrete = self.resolve(parts[0])
            self.put_mappings.append((concrete, body))
            self.mappings[concrete].setdefault("properties", {}).update(body.get("properties", {}))
            if "dynamic_templates" in body:
                self.mappings[concrete]["dynamic_templates"] = body["dynamic_templates"]
            return httpx.Response(200, json={"acknowledged": True})
        if request.method == "PUT":
            self.indexes[parts[0]] = {}
            self.created[parts[0]] = time.time()
            self.mappings[parts[0]] = body["mappings"]
            for alias in body.get("aliases", {}):
                self.aliases[alias] = parts[0]
            return httpx.Response(200, json={"acknowledged": True})
        if parts[0] == "_tasks":
            task = self.tasks.get(parts[1])
            if task is None:
                return httpx.Response(404)
            if request.method == "POST" and parts[-1] == "_cancel":
                self.cancelled_tasks.append(parts[1])
                self.tasks[parts[1]] = {**task, "completed": True, "response": {"canceled": "by user request"}}
                return httpx.Response(200, json={})
            if self.task_poll_failures > 0:
                self.task_poll_failures -= 1
                return httpx.Response(503)
            self.task_polled.set()
            if self.hold_tasks and parts[1] not in self.cancelled_tasks:
                return httpx.Response(200, json={"completed": False, "task": {"status": task["task"]["status"]}})
            polls = self.task_polls[parts[1]] = self.task_polls.get(parts[1], 0) + 1
            if polls <= self.task_running_polls:
                half = task["task"]["status"]["total"] // 2
                return httpx.Response(200, json={
                    "completed": False, "task": {"status": {**task["task"]["status"], "created": half}},
                })
            return httpx.Response(200, json=task)
        if parts[:2] == ["_cat", "indices"]:
            names = [n for n in self.indexes if fnmatch.fnmatchcase(n, parts[2])]
            rows = [{"index": n, "creation.date": str(int(self.created.get(n, 0) * 1000))} for n in names]
            return httpx.Response(200, json=rows) if rows else httpx.Response(404)
        if parts[0] == "_alias":
            target = self.aliases.get(parts[1])
            return httpx.Response(200, json={target: {"aliases": {parts[1]: {}}}}) if target else httpx.Response(404)
        if parts == ["_aliases"]:
            for action in body["actions"]:
                (kind, args), = action.items()
                if kind == "add":
                    self.aliases[args["alias"]] = args["index"]
                elif kind == "remove_index":
                    del self.indexes[args["index"]]
            return httpx.Response(200, json={"acknowledged": True})
        if parts == ["_reindex"]:
            if self.fail_reindex:
                return httpx.Response(400, json={})
            fields = body["source"].get("_source")
            source = self.docs(body["source"]["index"])
            dest = self.indexes[body["dest"]["index"]]
            for pid, doc in source.items():
                dest[pid] = {k: v for k, v in doc.items() if fields is None or k in fields}
                self._fix_types(body["dest"]["index"], dest[pid])
            failures = [{"cause": {"type": "mapper_parsing_exception"}}] if self.fail_task else []
            if request.url.params.get("wait_for_completion") == "false":
                task_id = f"node1:{len(self.tasks) + 1}"
                status = {"total": len(source), "created": len(source), "updated": 0}
                self.tasks[task_id] = {
                    "completed": True, "task": {"status": status}, "response": {**status, "failures": failures},
                }
                return httpx.Response(200, json={"task": task_id})
            return httpx.Response(200, json={"created": len(source), "failures": failures})
        if parts[-1] == "_mapping":
            concrete = self.resolve(parts[0])
            mappings = dict(self.mappings[concrete])
            fixed = self.attribute_types.get(concrete)
            if fixed and "attributes" in mappings.get("properties", {}):  # dynamic mapping adds a property per key
                properties = dict(mappings["properties"])
                text = {"fields": {"text": {"type": "text"}}}
                subfields = self.text_keys.get(concrete, set())
                properties["attributes"] = {**properties["attributes"], "properties": {
                    key: {"type": kind, **(text if key in subfields else {})} for key, kind in fixed.items()
                }}
                mappings["properties"] = properties
            return httpx.Response(200, json={concrete: {"mappings": mappings}})
        if request.method == "DELETE":
            if len(parts) == 1:
                self.indexes.pop(parts[0], None)
                self.aliases = {a: t for a, t in self.aliases.items() if t != parts[0]}  # an alias goes with its index
                return httpx.Response(200, json={})
            found = self.docs(parts[0]).pop(parts[2], None)
            return httpx.Response(200 if found is not None else 404, json={})
        if parts == ["_bulk"]:
            lines = iter([json.loads(line) for line in request.content.decode().strip().split("\n")])
            items = []
            for action in lines:
                (kind, meta), = action.items()
                if kind == "delete":
                    found = self.docs(meta["_index"]).pop(meta["_id"], None)
                    items.append({"delete": {"status": 200 if found is not None else 404}})
                    continue
                document = next(lines)
                if kind == "update":
                    items.append({"update": self._update(meta, document["script"]["params"])})
                    continue
                rejected = self._rejects(meta["_index"], document)
                if not rejected:
                    self.docs(meta["_index"])[meta["_id"]] = document
                    self._fix_types(meta["_index"], document)
                items.append({"index": {"status": 400 if rejected else 201}})
            return httpx.Response(200, json={"items": items})
        if parts[-1] == "_refresh":
            return httpx.Response(200, json={})
        if parts[-1] == "_count":
            return httpx.Response(200, json={"count": len(self.docs(parts[0]))})
        if parts[-1] == "_search":
            return self._search(self.docs(parts[0]), body)
        if parts[-1] == "_msearch":
            found = [self._search(self.docs(parts[0]), each) for each in searches(request)]
            return httpx.Response(200, json={"responses": [{"status": r.status_code, **r.json()} for r in found]})
        return httpx.Response(404)

    def _update(self, meta: dict, params: dict) -> dict:
        """What the partial-update script does to one product."""
        docs = self.docs(meta["_index"])
        if meta["_id"] not in docs:
            return {"status": 404, "error": {"type": "document_missing_exception"}}
        if meta["_id"] in self.busy_products:
            return {"status": 409, "error": {"type": "version_conflict_engine_exception"}}
        current = docs[meta["_id"]]
        attributes = {k: v for k, v in current.get("attributes", {}).items() if k not in params["remove"]}
        attributes.update(params["set"])
        if len(attributes) > params["max"]:
            return {"status": 400, "error": {"type": "illegal_argument_exception", "caused_by": {
                "type": "illegal_argument_exception", "reason": "attribute_limit_exceeded"}}}
        document = {k: v for k, v in current.items() if k != "attributes"}
        if attributes:
            document["attributes"] = attributes
        if self._rejects(meta["_index"], document):
            return {"status": 400, "error": {"type": "mapper_parsing_exception"}}
        docs[meta["_id"]] = document
        self._fix_types(meta["_index"], document)
        return {"status": 200}

    @staticmethod
    def _attribute_type(value: object) -> str:
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, (int, float)):
            return "double"
        return "keyword"  # text, or a list of text

    def _rejects(self, index: str, document: dict) -> bool:
        """What OpenSearch refuses per document: attributes when the mapping has none (strict root), or a value of
        another type than the first one seen for that key."""
        attributes = document.get("attributes")
        if attributes is None:
            return False
        if "attributes" not in self.mappings[self.resolve(index)].get("properties", {}):
            return True
        fixed = self.attribute_types.get(self.resolve(index), {})
        return any(fixed.get(key, self._attribute_type(v)) != self._attribute_type(v) for key, v in attributes.items())

    def _fix_types(self, index: str, document: dict) -> None:
        fixed = self.attribute_types.setdefault(self.resolve(index), {})
        templates = self.mappings[self.resolve(index)].get("dynamic_templates", [])
        multi = any("fields" in t.get("attribute_strings", {}).get("mapping", {}) for t in templates)
        for key, value in document.get("attributes", {}).items():
            if key not in fixed:  # a key keeps the mapping it first got
                fixed[key] = self._attribute_type(value)
                if multi and fixed[key] == "keyword":
                    self.text_keys.setdefault(self.resolve(index), set()).add(key)

    @staticmethod
    def _filter_clauses(node: dict | None) -> list[dict]:
        """The clauses of a filter: a bare clause, or a ``bool.filter`` list."""
        if not node or "match_all" in node:
            return []
        return list(node["bool"]["filter"]) if "bool" in node and "filter" in node["bool"] else [node]

    @classmethod
    def _matches(cls, doc: dict, clause: dict) -> bool:
        (kind, args), = clause.items()
        if kind == "bool":
            return any(cls._matches(doc, c) for c in args["should"])  # only should-of-terms is used for filters
        if kind == "exists":
            return args["field"].removeprefix("attributes.") in doc.get("attributes", {})
        (path, spec), = args.items()
        if path.endswith(".lower"):  # the lowercase copy; the normalizer applies to the searched value too
            path, spec = path.removesuffix(".lower"), {"value": spec, "case_insensitive": True}
        value = doc.get("attributes", {}).get(path.removeprefix("attributes.")) if path.startswith("attributes.") else doc.get(path)
        values = value if isinstance(value, list) else [value]
        if kind == "term":
            if isinstance(spec, dict):  # {"value": ..., "case_insensitive": true}
                wanted = spec["value"].lower() if spec.get("case_insensitive") else spec["value"]
                return any(
                    isinstance(v, str) and (v.lower() if spec.get("case_insensitive") else v) == wanted for v in values
                )
            return any(v == spec and isinstance(v, bool) == isinstance(spec, bool) for v in values)
        assert kind == "range", clause
        ops = {"gte": lambda a, b: a >= b, "gt": lambda a, b: a > b, "lte": lambda a, b: a <= b, "lt": lambda a, b: a < b}
        return any(
            isinstance(v, (int, float)) and not isinstance(v, bool) and all(ops[op](v, bound) for op, bound in spec.items())
            for v in values
        )

    @classmethod
    def _filtered(cls, docs: dict[str, dict], node: dict | None) -> dict[str, dict]:
        clauses = cls._filter_clauses(node)
        barred = {pid for clause in (node or {}).get("bool", {}).get("must_not", []) for pid in clause["ids"]["values"]}
        return {pid: d for pid, d in docs.items() if pid not in barred and all(cls._matches(d, c) for c in clauses)}

    @classmethod
    def _score(cls, doc: dict, node: dict) -> float | None:
        """A keyword query's score for ``doc``, or None when it does not match. ``multi_match`` sees the title and the
        attribute sub-fields it names: ``cross_fields`` needs all words (``and``) or ``2<75%`` of them across those."""
        (kind, args), = node.items()
        if kind == "dis_max":
            return max((s for s in (cls._score(doc, q) for q in args["queries"]) if s is not None), default=None)
        if kind == "constant_score":
            return None if cls._score(doc, args["filter"]) is None else args["boost"]
        if kind == "bool":
            if any(cls._score(doc, f) is None for f in args.get("filter", [])):
                return None
            required = [cls._score(doc, m) for m in args["must"]]
            if None in required:
                return None
            return sum(required) + sum(cls._score(doc, s) or 0.0 for s in args.get("should", []))
        if kind == "term":
            return 1.0 if cls._matches(doc, node) else None
        assert kind == "multi_match", node
        words = set(args["query"].lower().split())
        keys = [f.split("^")[0].split(".")[1] for f in args["fields"] if f.startswith("attributes.")]
        values = [doc["title"]] + [doc.get("attributes", {}).get(key, "") for key in keys]
        found = words & set(" ".join(" ".join(v) if isinstance(v, list) else str(v) for v in values).lower().split())
        needed = 1
        if args.get("operator") == "and":
            needed = len(words)
        elif "minimum_should_match" in args:
            assert args["minimum_should_match"] == "2<75%", args
            needed = len(words) if len(words) <= 2 else len(words) * 3 // 4
        return float(len(found)) if words and len(found) >= needed else None

    @classmethod
    def _search(cls, docs: dict[str, dict], body: dict) -> httpx.Response:
        """The answer with only what the request asked each hit to carry."""
        answer = cls._answer(docs, body).json()
        for hit in answer.get("hits", {}).get("hits", []):
            source = hit.pop("_source", {})
            if body.get("stored_fields") == "_none_":
                hit["fields"] = {"product_id": [hit.pop("_id")]}
            elif "_source" not in body or body["_source"] is True:
                hit["_source"] = source
            elif body["_source"]:
                hit["_source"] = cls._picked(source, body["_source"])
        return httpx.Response(200, json=answer)

    @staticmethod
    def _picked(source: dict, fields: list[str]) -> dict:
        kept = {key: value for key, value in source.items() if key in fields}
        keys = {field.removeprefix("attributes.") for field in fields if field.startswith("attributes.")}
        if keys and "attributes" not in fields:
            kept["attributes"] = {key: value for key, value in source.get("attributes", {}).items() if key in keys}
        return kept

    @classmethod
    def _answer(cls, docs: dict[str, dict], body: dict) -> httpx.Response:
        query = body.get("query", {})
        if is_spelling(body):
            return httpx.Response(200, json=_spelling(docs, body))
        if "knn" in query or "script_score" in query:
            base = query["knn"]["embedding"].get("filter") if "knn" in query else query["script_score"]["query"]
            docs = cls._filtered(docs, None if base == {"match_all": {}} else base)
            vector = (
                query["knn"]["embedding"]["vector"] if "knn" in query
                else query["script_score"]["script"]["params"]["query_value"]
            )
            scored = sorted(
                ((sum(a * b for a, b in zip(vector, d["embedding"])), pid) for pid, d in docs.items() if "embedding" in d),
                key=lambda item: (-item[0], item[1]),
            )
            hits = [{"_id": pid, "_score": (1 + c) / 2, "_source": docs[pid]} for c, pid in scored]
            return httpx.Response(200, json={"hits": {"hits": hits[: body["size"]]}})
        if body.get("size") == 0 and not query:  # attribute statistics over every product
            return httpx.Response(200, json={"hits": {"total": {"value": len(docs)}, "hits": []}, "aggregations": {
                name: cls._aggregate(spec, list(docs.values())) for name, spec in body.get("aggs", {}).items()
            }})
        if "search_after" in body or not query:  # a rebuild paging through every product
            after = body.get("search_after", [""])[0]
            ids = sorted(pid for pid in docs if pid > after)[: body["size"]]
            hits = [{"_id": pid, "_source": docs[pid], "sort": [pid]} for pid in ids]
            return httpx.Response(200, json={"hits": {"hits": hits}})
        must = query.get("bool", {}).get("must", [])
        inner = query
        if must and "multi_match" not in must[0]:  # the locale and filter wrapper around the keyword query
            docs = cls._filtered(docs, {"bool": {k: v for k, v in query["bool"].items() if k in ("filter", "must_not")}})
            inner = must[0]
        also: set[str] = set()  # products let in by ID beside the keyword query, with no score of their own
        if "should" in inner.get("bool", {}) and "must" not in inner["bool"]:
            inner, *ids = inner["bool"]["should"]
            also = {pid for each in ids for pid in each["constant_score"]["filter"]["ids"]["values"]}
        if "ids" in inner:  # pinned products fetched by ID
            hits = [{"_id": pid, "_score": 1.0, "_source": docs[pid]} for pid in inner["ids"]["values"] if pid in docs]
            return httpx.Response(200, json={"hits": {"total": {"value": len(hits)}, "hits": hits}})
        scored = sorted(
            ((0.0 if (own := cls._score(d, inner)) is None and pid in also else own, pid) for pid, d in docs.items()), key=lambda item: (-(item[0] or 0), item[1])
        )
        matched = [{"_id": pid, "_score": float(s), "_source": docs[pid]} for s, pid in scored if s is not None]
        # ``post_filter`` bounds the hits and the total but not the aggregations, as in OpenSearch.
        kept = cls._filtered({hit["_id"]: hit["_source"] for hit in matched}, body.get("post_filter"))
        hits = [hit for hit in matched if hit["_id"] in kept]
        found: dict = {"hits": {"total": {"value": len(hits)}, "hits": hits[body.get("from", 0) :][: body["size"]]}}
        if "aggs" in body:  # aggregations run over every match, not just the page
            found["aggregations"] = {
                name: cls._aggregate(spec, [hit["_source"] for hit in matched]) for name, spec in body["aggs"].items()
            }
        return httpx.Response(200, json=found)

    @classmethod
    def _aggregate(cls, spec: dict, matched: list[dict]) -> dict:
        """``terms`` (size, count-then-key order) and ``stats`` over the matched documents, as OpenSearch reports them,
        and a ``filter`` aggregation that narrows them for its sub-aggregations."""
        if "filter" in spec:
            narrowed = [d for d in matched if all(cls._matches(d, c) for c in cls._filter_clauses(spec["filter"]))]
            return {"doc_count": len(narrowed), **{
                name: cls._aggregate(sub, narrowed) for name, sub in spec.get("aggs", {}).items()
            }}
        subs = spec.get("aggs", {})
        (kind, args), = ((k, v) for k, v in spec.items() if k != "aggs")
        path = args["field"]
        lower, path = path.endswith(".lower"), path.removesuffix(".lower")
        path = "brand.raw" if path == "brand" else path
        values: list[list] = []
        for doc in matched:
            if path == "brand.raw":
                raw = doc.get("brand", "")
            else:
                raw = doc.get("attributes", {}).get(path.removeprefix("attributes."))
            if raw is not None:
                raw = raw if isinstance(raw, list) else [raw]
                values.append([fold(v) for v in raw] if lower else raw)
            elif subs:
                values.append([])
        if kind == "cardinality":
            return {"value": len({v for vs in values for v in vs})}
        if kind == "stats":
            numbers = [v for vs in values for v in vs if isinstance(v, (int, float)) and not isinstance(v, bool)]
            return {
                "count": len(numbers), "min": min(numbers) if numbers else None,
                "max": max(numbers) if numbers else None,
            }
        if kind in ("range", "histogram"):
            return FakeCluster._buckets(kind, args, values)
        assert kind == "terms" and args["order"] == [{"_count": "desc"}, {"_key": "asc"}], spec
        counts: dict = {}
        for vs in values:
            for key in {(int(v) if isinstance(v, bool) else v) for v in vs}:  # a boolean's key is 1 or 0
                counts[key] = counts.get(key, 0) + 1
        buckets = []
        for key, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[: args["size"]]:
            bucket = {"key": key, "doc_count": count}
            if path != "brand.raw" and any(isinstance(v, bool) for vs in values for v in vs):
                bucket["key_as_string"] = "true" if key else "false"
            if subs:  # over the products that hold the value
                held = [doc for doc, vs in zip(matched, values) if key in vs]
                bucket |= {name: cls._aggregate(sub, held) for name, sub in subs.items()}
            buckets.append(bucket)
        return {"buckets": buckets}

    @staticmethod
    def _buckets(kind: str, args: dict, values: list[list]) -> dict:
        """``range`` and ``histogram`` as OpenSearch reports them: a document counts once per bucket it has a value in;
        a histogram has a bucket at every multiple of the interval from its lowest to its highest value (or bound)."""
        per_doc = [[v for v in vs if isinstance(v, (int, float)) and not isinstance(v, bool)] for vs in values]
        if kind == "range":
            buckets = []
            for spec in args["ranges"]:
                low, high = spec.get("from"), spec.get("to")
                count = sum(
                    any((low is None or v >= low) and (high is None or v < high) for v in vs) for vs in per_doc
                )
                bucket = {"key": f"{low}-{high}", "doc_count": count}
                if low is not None:
                    bucket["from"] = low
                if high is not None:
                    bucket["to"] = high
                buckets.append(bucket)
            return {"buckets": buckets}
        assert args["min_doc_count"] == 0 and set(args["extended_bounds"]) == {"min", "max"}, args
        width = args["interval"]
        numbers = [v for vs in per_doc for v in vs]
        if not numbers:
            return {"buckets": []}
        first = math.floor(min(args["extended_bounds"]["min"], min(numbers)) / width)
        last = math.floor(max(args["extended_bounds"]["max"], max(numbers)) / width)
        counts = {i: 0 for i in range(first, last + 1)}
        for vs in per_doc:
            for i in {math.floor(v / width) for v in vs}:
                counts[i] += 1
        return {"buckets": [{"key": i * width, "doc_count": c} for i, c in counts.items()]}


class InlineExecutor(Executor):
    """Runs each submitted job at once, in the calling thread, so a test sees a finished job."""

    def submit(self, fn, /, *args, **kwargs):  # type: ignore[no-untyped-def]
        future: Future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:  # noqa: BLE001
            future.set_exception(exc)
        return future


@pytest.fixture
def cluster(backend, monkeypatch) -> FakeCluster:
    fake = FakeCluster()
    monkeypatch.setattr(catalog, "store", backend.accounts())
    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(fake)))
    )
    monkeypatch.setattr(catalog, "signup_mode", "open")
    monkeypatch.setattr(catalog, "storage", backend.storage)
    monkeypatch.setattr(catalog, "embedder", None)
    monkeypatch.setattr(catalog, "_index_specs", {})
    monkeypatch.setattr(catalog, "_attribute_types", {})
    monkeypatch.setattr(catalog, "query_log", None)
    monkeypatch.setattr(catalog, "usage", None)  # metering and limits are opt-in per test (tests/test_usage_quotas.py)
    monkeypatch.setattr(catalog, "free_max_products", 0)
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 0)
    monkeypatch.setattr(catalog, "merchandising", backend.merchandising())
    rebuilds = backend.rebuilds()
    monkeypatch.setattr(catalog, "rebuilds", rebuilds)
    monkeypatch.setattr(catalog, "syncs", backend.syncs())
    monkeypatch.setattr(catalog, "REBUILD_POLL_SECONDS", 0.0)
    monkeypatch.setattr(catalog, "WRITE_POLL_SECONDS", 0.001)
    monkeypatch.setattr(catalog, "WRITE_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(
        catalog, "rebuild_runner",
        RebuildRunner(
            rebuilds, catalog.run_rebuild, catalog.clean_rebuild, executor=InlineExecutor(), sleep=lambda _: None
        ),
    )
    return fake


@pytest.fixture
def query_log(cluster, backend, monkeypatch) -> QueryLog:
    log = backend.query_log()
    monkeypatch.setattr(catalog, "query_log", log)
    return log


@pytest.fixture
def model(cluster, monkeypatch) -> FakeEmbedder:
    fake = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", fake)
    return fake


@pytest.fixture
def api() -> TestClient:
    app = FastAPI(dependencies=[Depends(public_keys.key_scope)])
    app.include_router(catalog.router)
    rate_limit.install(app)
    public_keys.install(
        app,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=(catalog.router,),
    )
    return TestClient(app)


def _sign_up(api: TestClient, name: str) -> dict:
    response = api.post("/v1/accounts", json={"name": name})
    assert response.status_code == 201
    return response.json()


def _job(api: TestClient, key: dict, started: httpx.Response) -> dict:
    """The finished job behind a 202 answer (jobs run inline in tests)."""
    assert started.status_code == 202, started.text
    job = api.get(f"/v1/catalog/rebuilds/{started.json()['job']['job_id']}", headers=key).json()
    assert job["status"] in ("succeeded", "failed"), job
    return job


def _product(pid: str, title: str) -> dict:
    return {"product_id": pid, "locale": "us", "title": title}


def test_sign_up_load_search_and_delete(cluster, api) -> None:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}

    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        _product("P1", "red running shoes"), _product("P2", "blue running shoes"), _product("P3", "office chair"),
    ]})
    assert loaded.json() == {"received": 3, "accepted": 3, "failed": [], "vectors": False}
    assert api.get("/v1/account", headers=key).json()["product_count"] == 3

    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert [r["product_id"] for r in found["results"]] == ["P1", "P2"]

    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 204
    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 404
    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert [r["product_id"] for r in found["results"]] == ["P2"]


def test_accounts_only_see_their_own_catalogue(cluster, api) -> None:
    a, b = _sign_up(api, "A"), _sign_up(api, "B")
    api.put("/v1/catalog/products", headers={"X-API-Key": a["api_key"]}, json={"products": [_product("P1", "red shoes")]})

    as_b = {"X-API-Key": b["api_key"]}
    assert api.post("/v1/catalog/search", headers=as_b, json={"query": "red shoes"}).json()["results"] == []
    assert api.delete("/v1/catalog/products/P1", headers=as_b).status_code == 404
    assert api.get("/v1/account", headers=as_b).json()["product_count"] == 0
    assert len(cluster.indexes) == 1 and a["account_id"] in next(iter(cluster.indexes))


def test_missing_wrong_or_revoked_keys_get_401(cluster, api) -> None:
    account = _sign_up(api, "Acme")
    assert api.get("/v1/account").status_code == 401
    assert api.get("/v1/account", headers={"X-API-Key": "dsk_wrong"}).status_code == 401

    new = api.post("/v1/account/keys", headers={"X-API-Key": account["api_key"]}).json()
    revoke = api.delete(f"/v1/account/keys/{account['key_hint']}", headers={"X-API-Key": new["api_key"]})
    assert revoke.status_code == 204
    assert api.get("/v1/account", headers={"X-API-Key": account["api_key"]}).status_code == 401
    assert api.get("/v1/account", headers={"X-API-Key": new["api_key"]}).status_code == 200


def test_body_cannot_choose_the_account_and_batches_are_bounded(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    with_account = {"products": [_product("P1", "shoes")], "account_id": "acct-other"}
    assert api.put("/v1/catalog/products", headers=key, json=with_account).status_code == 422
    too_many = {"products": [_product(f"P{i}", "shoes") for i in range(catalog.MAX_PRODUCTS_PER_REQUEST + 1)]}
    assert api.put("/v1/catalog/products", headers=key, json=too_many).status_code == 422
    assert api.put("/v1/catalog/products", headers=key, json={"products": []}).status_code == 422


def test_search_before_any_load_is_empty_not_an_error(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    body = api.post("/v1/catalog/search", headers=key, json={"query": "shoes"}).json()
    assert body["results"] == [] and body["error"] is None


def test_sign_up_is_off_unless_enabled(cluster, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "signup_mode", "off")
    assert api.post("/v1/accounts", json={"name": "Acme"}).status_code == 404


def test_unconfigured_api_and_cluster_failures_return_503(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    cluster.fail = True
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "x")]}).status_code == 503
    assert api.get("/v1/account", headers=key).status_code == 503
    monkeypatch.setattr(catalog, "store", None)
    assert api.get("/v1/account", headers=key).status_code == 503


def test_with_a_model_products_are_embedded_and_search_is_hybrid(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        _product("P1", "red running shoes"), _product("P2", "grey sofa"), _product("P3", "office chair"),
    ]}).json()
    assert loaded["vectors"] is True and model.documents_embedded == 3
    (index,) = cluster.indexes
    assert all(len(doc["embedding"]) == 8 for doc in cluster.indexes[index].values())
    assert cluster.mappings[index]["_meta"]["embedding_model_version"] == "fake-model-d8"

    # No product has the word "couch"; the model still finds the sofa.
    found = api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()
    assert found["retrieval"] == "hybrid"
    assert found["results"][0]["product_id"] == "P2"

    # A keyword match that the model also agrees with comes first.
    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert found["results"][0]["product_id"] == "P1"


def test_an_index_made_without_vectors_stays_lexical(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    model = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", model)

    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P2", "blue sofa")]}).json()
    assert loaded["vectors"] is False and model.documents_embedded == 0
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    assert found["retrieval"] == "lexical" and len(found["results"]) == 2


def test_an_index_for_another_model_stays_lexical(cluster, model, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    other = FakeEmbedder()
    other.model_version = "other-model-d8"
    monkeypatch.setattr(catalog, "embedder", other)

    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P2", "sofa")]}).json()["vectors"] is False
    assert api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()["retrieval"] == "lexical"


def test_query_embedding_failure_falls_back_to_keywords(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    model.fail = True
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    assert found["retrieval"] == "lexical" and [r["product_id"] for r in found["results"]] == ["P1"]
    assert found["error"] is None


def test_document_embedding_failure_writes_nothing_and_returns_503(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    model.fail = True
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "sofa")]}).status_code == 503
    assert all(not docs for docs in cluster.indexes.values())


def _sofa_catalogue(api: TestClient, key: dict) -> None:
    api.put("/v1/catalog/products", headers=key, json={"products": [
        _product("P1", "grey sofa"), _product("P2", "red running shoes"), _product("P3", "office chair"),
    ]})


@pytest.mark.parametrize("profile", ["accurate", "compact", "exact"])
def test_each_vector_profile_builds_its_index_and_searches_hybrid(cluster, model, api, profile) -> None:
    account = api.post("/v1/accounts", json={"name": "Acme", "vector_profile": profile}).json()
    key = {"X-API-Key": account["api_key"]}
    _sofa_catalogue(api, key)

    (index,) = cluster.indexes
    field = cluster.mappings[index]["properties"]["embedding"]
    assert cluster.mappings[index]["_meta"]["vector_profile"] == profile
    assert {"accurate": "method" in field, "compact": field.get("mode") == "on_disk", "exact": "method" not in field
            and "mode" not in field}[profile]
    found = api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()
    assert found["retrieval"] == "hybrid" and found["results"][0]["product_id"] == "P1"
    state = api.get("/v1/account", headers=key).json()
    assert (state["vector_profile"], state["index_vector_profile"], state["search"], state["reindex_needed"]) == (
        profile, profile, "hybrid", False
    )


def test_changing_the_profile_rebuilds_behind_the_alias_and_reuses_vectors(cluster, model, api) -> None:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    _sofa_catalogue(api, key)
    (old,) = cluster.indexes
    embedded = model.documents_embedded

    started = api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "exact"})
    assert started.json()["vector_profile"] == "exact"
    job = _job(api, key, started)
    assert (job["status"], job["documents_total"], job["documents_done"], job["reused_vectors"]) == (
        "succeeded", 3, 3, True
    )
    assert model.documents_embedded == embedded  # copied inside the cluster, not embedded again
    (new,) = cluster.indexes
    assert new != old and cluster.resolve(f"discovery-products-v2-{account['account_id']}") == new
    assert cluster.mappings[new]["_meta"]["vector_profile"] == "exact"
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["results"][0]["product_id"] == "P1"
    assert api.get("/v1/account", headers=key).json()["index_vector_profile"] == "exact"

    # Asking for the profile the index already has does nothing.
    again = api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "exact"})
    assert again.status_code == 200 and again.json()["job"] is None and set(cluster.indexes) == {new}


def test_reindex_upgrades_an_index_from_before_models_and_aliases(cluster, api, monkeypatch) -> None:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    alias = f"discovery-products-v2-{account['account_id']}"
    # An index as the first catalogue release made it: a plain index under the account's name, with no vectors.
    cluster.indexes[alias] = {"P1": {"product_id": "P1", "locale": "us", "title": "grey sofa"}}
    cluster.mappings[alias] = {"_meta": {"mapping_version": "v2"}, "properties": {}}
    model = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", model)
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is True

    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert (job["status"], job["documents_done"], job["reused_vectors"]) == ("succeeded", 1, False)
    assert model.documents_embedded == 1 and alias not in cluster.indexes and alias in cluster.aliases
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["retrieval"] == "hybrid"
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False


def test_a_new_model_means_embedding_again(cluster, model, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _sofa_catalogue(api, key)
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    monkeypatch.setattr(catalog, "embedder", other)
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["retrieval"] == "lexical"

    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert job["reused_vectors"] is False and other.documents_embedded == 3
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["retrieval"] == "hybrid"


def test_a_failed_rebuild_leaves_the_old_index_serving(cluster, model, api) -> None:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    _sofa_catalogue(api, key)
    (old,) = cluster.indexes
    cluster.fail_reindex = True

    job = _job(api, key, api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "compact"}))
    assert job["status"] == "failed" and "reindex failed to start" in job["error"]
    assert set(cluster.indexes) == {old}  # the half-built index was removed
    assert cluster.resolve(f"discovery-products-v2-{account['account_id']}") == old
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["results"][0]["product_id"] == "P1"
    # The account asked for compact; the index is still accurate, and the account says a rebuild is pending.
    state = api.get("/v1/account", headers=key).json()
    assert (state["vector_profile"], state["index_vector_profile"], state["reindex_needed"]) == ("compact", "accurate", True)


def test_without_a_model_profiles_are_stored_and_reindex_rebuilds_by_keyword(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _sofa_catalogue(api, key)
    changed = api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "compact"})
    assert changed.status_code == 200 and changed.json() == {"vector_profile": "compact", "job": None}
    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert (job["status"], job["reused_vectors"]) == ("succeeded", False)
    state = api.get("/v1/account", headers=key).json()
    assert (state["search"], state["reindex_needed"]) == ("lexical", False)


def test_unknown_profiles_are_rejected(cluster, api) -> None:
    assert api.post("/v1/accounts", json={"name": "Acme", "vector_profile": "fast"}).status_code == 422
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    assert api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "faiss"}).status_code == 422


def test_searches_are_logged_per_account_and_reported(cluster, query_log, api) -> None:
    a, b = _sign_up(api, "A"), _sign_up(api, "B")
    ka, kb = {"X-API-Key": a["api_key"]}, {"X-API-Key": b["api_key"]}
    before_load = api.post("/v1/catalog/search", headers=ka, json={"query": "sofa"}).json()
    assert before_load["query_id"]  # a search with no catalogue yet is still a zero-result search
    _sofa_catalogue(api, ka)
    for query in ["Sofa", "sofa", "couch", "office chair"]:
        found = api.post("/v1/catalog/search", headers=ka, json={"query": query}).json()
        assert found["query_id"] and found["query_id"] != before_load["query_id"]
    api.post("/v1/catalog/search", headers=ka, json={"query": "sofa", "page": 2})
    api.post("/v1/catalog/search", headers=kb, json={"query": "private query"})

    summary = api.get("/v1/analytics/summary", headers=ka).json()
    assert (summary["searches"], summary["unique_queries"], summary["zero_result_searches"]) == (5, 3, 2)
    assert summary["zero_result_rate"] == 0.4 and summary["latency_p50_ms"] is not None
    top = api.get("/v1/analytics/top-queries", headers=ka).json()["queries"]
    assert [(q["query"], q["searches"]) for q in top] == [("sofa", 3), ("couch", 1), ("office chair", 1)]
    zero = api.get("/v1/analytics/zero-result-queries", headers=ka).json()["queries"]
    assert [(q["query"], q["zero_result_searches"]) for q in zero] == [("sofa", 1), ("couch", 1)]  # ties: more searches first
    other = api.get("/v1/analytics/top-queries", headers=kb).json()["queries"]
    assert [q["query"] for q in other] == ["private query"]


def test_analytics_needs_a_key_bounded_windows_and_the_log(cluster, api, monkeypatch, backend) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    assert api.get("/v1/analytics/summary", headers=key).status_code == 503  # logging is off
    assert api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()["query_id"] is None
    monkeypatch.setattr(catalog, "query_log", backend.query_log())
    assert api.get("/v1/analytics/summary").status_code == 401
    assert api.get("/v1/analytics/summary?days=0", headers=key).status_code == 422
    assert api.get("/v1/analytics/top-queries?limit=101", headers=key).status_code == 422


def test_a_broken_log_never_breaks_search(cluster, api, monkeypatch) -> None:
    class Broken:
        def record(self, event):  # type: ignore[no-untyped-def]
            raise OSError("disk full")

    monkeypatch.setattr(catalog, "query_log", Broken())
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _sofa_catalogue(api, key)
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})
    assert found.status_code == 200 and found.json()["results"] and found.json()["query_id"] is None


# ---- click and conversion events --------------------------------------------------------------------------------


def _stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _searched(api: TestClient, key: dict, query: str = "sofa", **body) -> dict:
    found = api.post("/v1/catalog/search", headers=key, json={"query": query, **body}).json()
    assert found["query_id"]
    return found


def _event(query_id: str, object_id, action: str = "click", **extra) -> dict:
    return {
        "action_name": action, "query_id": query_id, "timestamp": _stamp(),
        "event_attributes": {"object": {"object_id": object_id}}, **extra,
    }


def test_events_are_recorded_validated_and_reported(cluster, query_log, api) -> None:
    ka = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    kb = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    _sofa_catalogue(api, ka)
    found = _searched(api, ka)
    first = found["results"][0]["product_id"]
    other = _searched(api, kb, "private")
    batch = [
        _event(found["query_id"], first, client_id="client-zqx7", session_id="session-zqx7", user_id="user-zqx7",
               message="message-zqx7", user_query="sofa", application="app-zqx7"),
        _event(found["query_id"], first, "add_to_cart"),
        _event(found["query_id"], first, "purchase"),
        _event(found["query_id"], first, "view"),
        _event(other["query_id"], first),
        _event(found["query_id"], "missing"),
        {**_event(found["query_id"], first), "timestamp": "yesterday"},
    ]
    response = api.post("/v1/catalog/events", headers=ka, json={"events": batch})
    assert response.status_code == 200, response.text
    assert response.json() == {"accepted": 3, "duplicates": 0, "rejected": [
        {"index": 3, "reason": "unsupported_action"}, {"index": 4, "reason": "unknown_query"},
        {"index": 5, "reason": "not_in_results"}, {"index": 6, "reason": "bad_timestamp"},
    ]}
    dup = {**batch[0], "position": {"ordinal": 99}}
    again = api.post("/v1/catalog/events", headers=ka, json={"events": [dup]}).json()
    assert (again["accepted"], again["duplicates"]) == (0, 1)
    # Identity fields are accepted and dropped.
    stored = api.get("/v1/analytics/ubi-export?kind=events", headers=ka).text
    # Distinctive sentinels: short values like "c1" can occur by chance inside a random query_id.
    assert "zqx7" not in stored

    summary = api.get("/v1/analytics/summary", headers=ka).json()
    assert summary["clicked_searches"] == 1 and summary["click_through_rate"] == 1.0
    assert summary["purchase_searches"] == 1 and summary["conversion_rate"] == 1.0
    assert summary["mean_click_position"] == 1.0


def test_events_batch_bounds_and_auth(cluster, query_log, api) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    event = _event("q", "P1")
    assert api.post("/v1/catalog/events", headers=key, json={"events": [event] * 101}).status_code == 422
    assert api.post("/v1/catalog/events", headers=key, json={"events": []}).status_code == 422
    assert api.post("/v1/catalog/events", json={"events": [event]}).status_code == 401
    assert api.post("/v1/catalog/events", headers=key, json={"events": [{"timestamp": _stamp()}]}).status_code == 422
    assert len(api.post("/v1/catalog/events", headers=key, json={"events": [event] * 100}).json()["rejected"]) == 100


def test_events_need_the_log(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    assert api.post("/v1/catalog/events", headers=key, json={"events": [_event("q", "P1")]}).status_code == 503
    assert api.get("/v1/analytics/low-engagement-queries", headers=key).status_code == 503
    assert api.get("/v1/analytics/ubi-export?kind=queries", headers=key).status_code == 503


def test_position_on_page_two_is_the_rank_across_pages(cluster, query_log, api) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product(f"S{i}", f"sofa {i}") for i in range(5)]})
    found = _searched(api, key, "sofa", page=2, page_size=2)
    target = found["results"][1]["product_id"]
    assert api.post("/v1/catalog/events", headers=key, json={"events": [_event(found["query_id"], target)]}).json()["accepted"] == 1
    export = api.get("/v1/analytics/ubi-export?kind=events", headers=key)
    line = json.loads(export.text.strip())
    assert line["event_attributes"]["position"] == {"ordinal": 4}  # (2-1)*2 + 1 + 1


def test_low_engagement_and_export_routes(cluster, query_log, api) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    _sofa_catalogue(api, key)
    for _ in range(5):
        found = _searched(api, key)
    api.post("/v1/catalog/events", headers=key, json={"events": [_event(found["query_id"], found["results"][0]["product_id"])]})
    low = api.get("/v1/analytics/low-engagement-queries", headers=key).json()
    assert low["queries"] == [{"query": "sofa", "searches": 5, "clicked_searches": 1, "click_through_rate": 0.2}]
    assert api.get("/v1/analytics/low-engagement-queries?min_searches=6", headers=key).json()["queries"] == []
    assert api.get("/v1/analytics/low-engagement-queries?min_searches=0", headers=key).status_code == 422

    queries = api.get("/v1/analytics/ubi-export?kind=queries", headers=key)
    assert queries.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in queries.text.splitlines()]
    assert len(lines) == 5 and lines[-1]["query_id"] == found["query_id"]
    assert set(lines[0]) == {"query_id", "user_query", "timestamp", "query_response_hit_ids", "object_id_field",
                             "application", "query_attributes"}
    assert lines[0]["query_attributes"]["page_size"] == 10
    assert len(api.get("/v1/analytics/ubi-export?kind=queries&limit=2", headers=key).text.splitlines()) == 2
    assert api.get("/v1/analytics/ubi-export?kind=other", headers=key).status_code == 422
    assert api.get("/v1/analytics/ubi-export?kind=events&limit=100001", headers=key).status_code == 422
    events = [json.loads(line) for line in api.get("/v1/analytics/ubi-export?kind=events", headers=key).text.splitlines()]
    assert len(events) == 1 and events[0]["event_attributes"]["object"]["object_id_type"] == "product"


def test_events_are_rate_limited_per_account(cluster, query_log, api) -> None:
    ka = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    kb = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://", events="2/minute")
    body = {"events": [_event("q", "P1")]}
    assert [api.post("/v1/catalog/events", headers=ka, json=body).status_code for _ in range(3)] == [200, 200, 429]
    assert api.post("/v1/catalog/events", headers=kb, json=body).status_code == 200


@pytest.mark.parametrize("hybrid", [False, True])
def test_disjunctive_facets_leave_the_results_and_total_unchanged(cluster, api, monkeypatch, hybrid) -> None:
    if hybrid:
        monkeypatch.setattr(catalog, "embedder", FakeEmbedder())
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    products = [
        {**_product(pid, title), "attributes": {"category": category, "color": color}}
        for pid, title, category, color in [
            ("A", "grey sofa", "Sofas", "grey"), ("B", "blue sofa", "Sofas", "blue"),
            ("C", "grey sofa bed", "Beds", "grey"), ("D", "sofa table", "Tables", "oak"),
        ]
    ]
    assert api.put("/v1/catalog/products", headers=key, json={"products": products}).status_code == 200
    filters = {"category": ["Sofas", "Beds"], "color": "grey"}
    plain = api.post("/v1/catalog/search", headers=key, json={"query": "sofa", "filters": filters}).json()
    faceted = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "filters": filters, "facets": ["category", "color"],
    }).json()
    assert faceted["retrieval"] == ("hybrid" if hybrid else "lexical")
    assert faceted["total_matches"] == plain["total_matches"] == 2
    assert [r["product_id"] for r in faceted["results"]] == [r["product_id"] for r in plain["results"]]
    assert {r["product_id"] for r in faceted["results"]} == {"A", "C"}
    counts = {k: {v["value"]: v["count"] for v in f["values"]} for k, f in faceted["facets"].items()}
    assert counts["category"] == {"Sofas": 1, "Beds": 1}  # the colour filter still applies; Tables are oak
    assert counts["color"] == {"grey": 2, "blue": 1}  # the category filter still applies; oak is a table


def test_only_so_many_searches_are_worked_on_at_once(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    account = catalog.store.authenticate(key["X-API-Key"])
    monkeypatch.setattr(catalog, "search_slots", threading.BoundedSemaphore(2))
    lock, now, most = threading.Lock(), [0], [0]
    original = catalog._search_text

    def slow(*args, **kwargs):  # type: ignore[no-untyped-def]
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        try:
            return original(*args, **kwargs)
        finally:
            with lock:
                now[0] -= 1

    monkeypatch.setattr(catalog, "_search_text", slow)
    answers: list[int] = []
    request = catalog.ProductSearchRequest(query="sofa")
    threads = [
        threading.Thread(target=lambda: answers.append(catalog.run_search(account, request).total_matches))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == [1] * 8 and most == [2]


def test_a_failed_search_gives_its_slot_back_and_a_job_takes_none(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    monkeypatch.setattr(catalog, "search_slots", slots := threading.BoundedSemaphore(1))
    cluster.fail = True
    assert api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).status_code == 503
    assert api.post("/v1/catalog/suggest", headers=key, json={"query": "sof"}).status_code == 503
    cluster.fail = False
    assert api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()["total_matches"] == 1
    with slots:  # every slot taken: a background job, which brings its own engine, still runs
        account = catalog.store.authenticate(key["X-API-Key"])
        found = catalog.run_search(account, catalog.ProductSearchRequest(query="sofa"), engine=catalog.engine)
        assert found.total_matches == 1
