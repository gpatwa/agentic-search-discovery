"""The pure parts of scripts/wands_keyword_benchmark.py. The run itself needs WANDS and a cluster."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[3] / "scripts" / "wands_keyword_benchmark.py"
_SPEC = importlib.util.spec_from_file_location("wands_keyword_benchmark", _PATH)
bench = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(bench)  # type: ignore[union-attr]


def test_records_fit_the_service_limits_and_an_empty_class_is_no_category() -> None:
    row = {"product_id": "7", "product_name": "Oak desk", "product_class": "x" * 300,
           "product_description": "d", "product_features": "f"}
    record = bench.to_record(row)
    assert (record.title, record.description, record.bullets) == ("Oak desk", "d", "f")
    assert record.attributes == {"category": "x" * 255}
    assert bench.to_record({**row, "product_class": " "}).attributes == {}


def test_summary_and_baseline_comparison() -> None:
    report = bench.summarize({"a": 1.0, "b": 0.0, "c": 0.5}, [0, 9, 40])
    assert report["ndcg_at_10"] == pytest.approx(0.5) and report["median_total"] == 9
    assert (report["queries_under_10_results"], report["zero_result_queries"]) == (2, 1)
    against = bench.compare({"a": 1.0, "b": 0.5}, {"a": 0.5, "b": 0.0, "gone": 1.0})
    assert (against["queries"], against["ndcg_at_10_difference"], against["ci95"]) == (2, 0.5, [0.5, 0.5])
