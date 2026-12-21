"""The catalogue depends on the ``SearchEngine`` protocol, not on OpenSearch: only a few modules may import it."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from app.engine import protocol
from app.engine.opensearch import OpenSearchEngine

APP = Path(__file__).resolve().parent.parent / "app"

# Modules allowed to import ``app.opensearch`` (a path prefix ending in "/" allows a whole package).
OPENSEARCH_IMPORTERS = (
    "opensearch/",  # the package itself
    "engine/opensearch.py",  # the OpenSearch implementation of the protocol
    "main.py",  # wires the engine once, and also runs the legacy experience search over the cluster
    "evaluation/product_search.py",  # the offline BM25 benchmark over the demo index, not the catalogue
)
# Modules allowed to import ``app.engine.opensearch``.
ENGINE_IMPLEMENTATION_IMPORTERS = (
    "main.py",  # picks the engine for the API
    "engine/__init__.py",  # create_engine, for command-line tools and background jobs
)


def _imports(tree: ast.AST) -> set[str]:
    """Every module name imported anywhere in the file; ``from app import opensearch`` counts as ``app.opensearch``."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _is(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _allowed(relative: str, allowed: tuple[str, ...]) -> bool:
    return any(relative.startswith(a) if a.endswith("/") else relative == a for a in allowed)


def _violations(package: str, allowed: tuple[str, ...]) -> list[str]:
    bad = []
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if _allowed(relative, allowed):
            continue
        for module in sorted(_imports(ast.parse(path.read_text(encoding="utf-8")))):
            if _is(module, package):
                bad.append(f"app/{relative} imports {module}")
    return bad


def test_only_the_engine_wiring_imports_opensearch() -> None:
    bad = _violations("app.opensearch", OPENSEARCH_IMPORTERS)
    assert not bad, "these modules must use app.engine, not app.opensearch: " + "; ".join(bad)


def test_only_main_and_create_engine_import_the_opensearch_engine() -> None:
    bad = _violations("app.engine.opensearch", ENGINE_IMPLEMENTATION_IMPORTERS)
    assert not bad, "these modules must use app.engine, not the implementation: " + "; ".join(bad)


def test_opensearch_engine_has_every_protocol_method_with_the_same_parameters() -> None:
    names = [n for n in dir(protocol.SearchEngine) if not n.startswith("_") and callable(getattr(protocol.SearchEngine, n))]
    assert names, "the protocol has no methods?"
    for name in names:
        wanted = [p for p in inspect.signature(getattr(protocol.SearchEngine, name)).parameters if p != "self"]
        actual = [p for p in inspect.signature(getattr(OpenSearchEngine, name)).parameters if p != "self"]
        assert actual == wanted, f"OpenSearchEngine.{name}{tuple(actual)} differs from the protocol's {tuple(wanted)}"
