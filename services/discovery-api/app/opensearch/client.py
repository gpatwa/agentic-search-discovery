"""Minimal OpenSearch REST client over httpx; no credentials in repr, logs or errors."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence
from urllib.parse import quote

import httpx

from app.engine.errors import EngineError, EngineUnavailable


class OpenSearchError(EngineError):
    """The cluster rejected a request."""


class OpenSearchUnavailable(OpenSearchError, EngineUnavailable):
    """The cluster could not be reached or answered with a server error; callers may degrade."""



class OpenSearchClient:
    def __init__(
        self,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        verify_tls: bool = True,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        auth = (username, password) if username and password else None
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            auth=auth,
            verify=verify_tls,
            timeout=timeout,
            transport=transport,
        )

    def __repr__(self) -> str:
        return f"OpenSearchClient(base_url={str(self._http.base_url)!r})"

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            # Only the exception type is reported: messages can echo URLs with embedded credentials.
            raise OpenSearchUnavailable(f"opensearch unreachable ({type(exc).__name__})") from None
        if response.status_code >= 500 or response.status_code == 429:
            raise OpenSearchUnavailable(f"opensearch unavailable (HTTP {response.status_code})")
        return response

    def health(self) -> str:
        response = self._request("GET", "/_cluster/health")
        if response.status_code != 200:
            raise OpenSearchError(f"cluster health failed (HTTP {response.status_code})")
        return str(response.json().get("status", "unknown"))

    def index_exists(self, name: str) -> bool:
        return self._request("HEAD", f"/{name}").status_code == 200

    def alias_exists(self, name: str) -> bool:
        return self._request("HEAD", f"/_alias/{name}").status_code == 200

    def create_index(self, name: str, body: Mapping[str, Any]) -> None:
        response = self._request("PUT", f"/{name}", json=body)
        if response.status_code not in (200, 201):
            raise OpenSearchError(f"create index failed (HTTP {response.status_code})")

    def alias_targets(self, alias: str) -> list[str]:
        """The indexes ``alias`` points at; empty if no such alias (``alias`` may then be a plain index)."""
        response = self._request("GET", f"/_alias/{alias}")
        if response.status_code == 404:
            return []
        if response.status_code != 200:
            raise OpenSearchError(f"get alias failed (HTTP {response.status_code})")
        return sorted(response.json())

    def indices_matching(self, pattern: str) -> list[str]:
        """Names of every index (open or closed) matching a wildcard ``pattern``; empty if none. Callers must filter
        the result by exact name before acting on it."""
        response = self._request(
            "GET", f"/_cat/indices/{quote(pattern, safe='*')}",
            params={"format": "json", "h": "index", "expand_wildcards": "all"},
        )
        if response.status_code == 404:
            return []
        if response.status_code != 200:
            raise OpenSearchError(f"list indexes failed (HTTP {response.status_code})")
        return sorted(str(row["index"]) for row in response.json() if "index" in row)

    def index_creation_times(self, pattern: str) -> dict[str, float]:
        """When each index matching a wildcard ``pattern`` was created, in epoch seconds; empty if none. An index
        without a readable creation date is left out. Callers must filter by exact name before acting."""
        response = self._request(
            "GET", f"/_cat/indices/{quote(pattern, safe='*')}",
            params={"format": "json", "h": "index,creation.date", "expand_wildcards": "all"},
        )
        if response.status_code == 404:
            return {}
        if response.status_code != 200:
            raise OpenSearchError(f"list indexes failed (HTTP {response.status_code})")
        created: dict[str, float] = {}
        for row in response.json():
            millis = str(row.get("creation.date", ""))
            if "index" in row and millis.isdigit():
                created[str(row["index"])] = int(millis) / 1000
        return created

    def update_aliases(self, actions: list[Mapping[str, Any]]) -> None:
        """Apply alias actions atomically."""
        response = self._request("POST", "/_aliases", json={"actions": actions})
        if response.status_code != 200:
            raise OpenSearchError(f"alias update failed (HTTP {response.status_code})")

    def start_reindex(self, source: Mapping[str, Any], dest: str) -> str:
        """Start a copy inside the cluster and return its task ID without waiting for it. Poll ``task_status``."""
        response = self._request(
            "POST", "/_reindex", params={"wait_for_completion": "false"},
            json={"source": source, "dest": {"index": dest}},
        )
        if response.status_code != 200:
            raise OpenSearchError(f"reindex failed to start (HTTP {response.status_code})")
        task = response.json().get("task")
        if not isinstance(task, str) or not task:
            raise OpenSearchError("reindex did not return a task")
        return task

    def task_status(self, task_id: str) -> dict[str, Any]:
        """The task API's answer: ``completed``, ``task.status`` (total, created, updated) and, once done, ``response``
        (with ``failures``) or ``error``."""
        response = self._request("GET", f"/_tasks/{quote(task_id, safe=':')}")
        if response.status_code != 200:
            raise OpenSearchError(f"task status failed (HTTP {response.status_code})")
        return dict(response.json())

    def cancel_task(self, task_id: str) -> None:
        """Ask the cluster to stop a task; one it no longer knows is not an error."""
        response = self._request("POST", f"/_tasks/{quote(task_id, safe=':')}/_cancel")
        if response.status_code not in (200, 404):
            raise OpenSearchError(f"task cancel failed (HTTP {response.status_code})")

    def delete_index(self, index: str) -> None:
        response = self._request("DELETE", f"/{index}")
        if response.status_code not in (200, 404):
            raise OpenSearchError(f"delete index failed (HTTP {response.status_code})")

    def get_mapping(self, index: str) -> dict[str, Any]:
        response = self._request("GET", f"/{index}/_mapping")
        if response.status_code != 200:
            raise OpenSearchError(f"get mapping failed (HTTP {response.status_code})")
        return dict(response.json())

    def put_mapping(self, index: str, body: Mapping[str, Any]) -> None:
        """Add fields (and dynamic templates) to an existing index's mapping."""
        response = self._request("PUT", f"/{index}/_mapping", json=body)
        if response.status_code != 200:
            raise OpenSearchError(f"put mapping failed (HTTP {response.status_code})")

    def bulk(self, index: str, documents: list[tuple[str, Mapping[str, Any]]]) -> list[int]:
        """Upsert documents by ID; returns one HTTP-style status per document, in order."""
        lines: list[Mapping[str, Any]] = []
        for document_id, document in documents:
            lines.append({"index": {"_index": index, "_id": document_id}})
            lines.append(document)
        return [int(item.get("status", 500)) for item in self.bulk_actions(lines, len(documents))]

    def bulk_actions(self, lines: Sequence[Mapping[str, Any]], actions: int) -> list[dict[str, Any]]:
        """Send ``_bulk`` lines holding ``actions`` actions; returns each action's result, in order."""
        content = "\n".join(json.dumps(line, separators=(",", ":")) for line in lines) + "\n"
        response = self._request(
            "POST", "/_bulk", content=content, headers={"Content-Type": "application/x-ndjson"}
        )
        if response.status_code != 200:
            raise OpenSearchError(f"bulk failed (HTTP {response.status_code})")
        items = response.json().get("items", [])
        if len(items) != actions:
            raise OpenSearchError("bulk response did not match the request")
        return [dict(next(iter(item.values()))) for item in items]

    def delete_document(self, index: str, document_id: str) -> bool:
        """Delete one document; True if it existed. Refreshes so the next search no longer sees it."""
        response = self._request("DELETE", f"/{index}/_doc/{quote(document_id, safe='')}", params={"refresh": "true"})
        if response.status_code == 404:
            return False
        if response.status_code != 200:
            raise OpenSearchError(f"delete failed (HTTP {response.status_code})")
        return True

    def refresh(self, index: str) -> None:
        self._request("POST", f"/{index}/_refresh")

    def count(self, index: str) -> int:
        response = self._request("GET", f"/{index}/_count")
        if response.status_code != 200:
            raise OpenSearchError(f"count failed (HTTP {response.status_code})")
        return int(response.json().get("count", 0))

    def search(self, index: str, body: Mapping[str, Any]) -> dict[str, Any]:
        response = self._request("POST", f"/{index}/_search", json=body)
        if response.status_code != 200:
            raise OpenSearchError(f"search failed (HTTP {response.status_code})")
        return dict(response.json())

    def search_many(self, index: str, bodies: Sequence[Mapping[str, Any]]) -> list[dict[str, Any] | OpenSearchError]:
        """Several searches in one request, run side by side by the cluster. One result per body, in order; a search
        that failed is returned as its error, so the others still count. Raises if the whole request fails."""
        content = "".join(f"{{}}\n{json.dumps(body, separators=(',', ':'))}\n" for body in bodies)
        response = self._request(
            "POST", f"/{index}/_msearch", content=content, headers={"Content-Type": "application/x-ndjson"}
        )
        if response.status_code != 200:
            raise OpenSearchError(f"multi search failed (HTTP {response.status_code})")
        found = response.json().get("responses", [])
        if len(found) != len(bodies):
            raise OpenSearchError("multi search response did not match the request")

        def result(one: Mapping[str, Any]) -> dict[str, Any] | OpenSearchError:
            status = int(one.get("status", 200))
            if status >= 500 or status == 429:
                return OpenSearchUnavailable(f"opensearch unavailable (HTTP {status})")
            if status != 200 or "error" in one:
                return OpenSearchError(f"search failed (HTTP {status})")
            return dict(one)

        return [result(one) for one in found]
