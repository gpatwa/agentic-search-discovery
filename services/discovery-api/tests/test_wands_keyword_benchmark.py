"""The pure parts of scripts/wands_keyword_benchmark.py. The run itself needs WANDS and a cluster."""

from __future__ import annotations

import importlib.util
import random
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


@pytest.mark.parametrize(("query", "ranked", "read_as", "cause"), [
    ("oak desks", ["x", "y", "a"], "Desks", "not graded"),
    ("oka desk", [], None, "unknown word"),
    ("oka desk", ["b", "a"], "Desks", "unknown word"),
    ("oak desk", ["b", "a"], "Chairs", "wrong type"),
    ("oak desks", ["b", "a"], "Teen|Desks", "order"),
    ("tall desk", ["b", "a"], "Desks", "other words"),
    ("tall desk", ["b", "a"], None, "other words"),
])
def test_diagnosis_names_the_first_cause_that_applies(query: str, ranked: list[str], read_as: str | None, cause: str) -> None:
    grades = {"a": "Exact", "b": "Irrelevant"}
    words = {"a": {"oak", "desk"}, "b": {"tall", "chair"}}
    types = {"a": {"Desks"}, "b": {"Chairs"}}
    assert bench.diagnose(query, ranked, grades, read_as, words, types, {"oak", "desk", "tall", "chair"}) == cause


def test_causes_count_imperfect_queries_and_the_score_they_lose() -> None:
    causes = bench.summarize_causes({"a": 1.0, "b": 0.0, "c": 0.5, "d": 1.0}, {"a": "order", "b": "order", "c": "wrong type", "d": "order"})
    assert causes["order"] == {"queries": 1, "lost": 0.25}
    assert causes["wrong type"] == {"queries": 1, "lost": 0.125}
    assert causes["unknown word"] == {"queries": 0, "lost": 0}


def test_a_typing_error_changes_one_long_word_and_never_its_first_letter() -> None:
    for seed in range(200):
        wrong = bench.misspell("Big velvet 3/4 bed", random.Random(seed))
        assert wrong != "Big velvet 3/4 bed" and wrong.startswith("Big v") and wrong.endswith(" 3/4 bed")
    assert bench.misspell("bed 90x200", random.Random(1)) == "bed 90x200"
