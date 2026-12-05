"""The calibration script: refuses live runs without confirmation, and runs end to end on a tiny WANDS-shaped folder."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.evaluation.calibrate_relevance_judge import load_wands_pairs, main, product_text


class FakeBackend:
    requests_sent = 0
    model = "fake"

    def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        FakeBackend.requests_sent = 0

    def complete(self, system_prompt: str, user_json: str) -> str:
        FakeBackend.requests_sent += 1
        product = json.loads(user_json)["product"]
        return json.dumps({"label": "Exact" if ("sofa" in product or "lamp" in product) else "Irrelevant"})


def _write(folder: Path) -> None:
    (folder / "query.csv").write_text("query_id\tquery\tquery_class\n0\tblue sofa\tSofas\n1\tlamp\tLamps\n", encoding="utf-8")
    (folder / "product.csv").write_text(
        "product_id\tproduct_name\tproduct_class\tcategory hierarchy\tproduct_description\tproduct_features\t"
        "rating_count\taverage_rating\treview_count\n"
        "10\tblue sofa\tSofas\tF\ta sofa\tsoft\t1\t5\t1\n"
        "11\tsteel table\tTables\tF\ta table\thard\t1\t5\t1\n"
        "12\tdesk lamp\tLamps\tF\ta lamp\tbright\t1\t5\t1\n",
        encoding="utf-8",
    )
    (folder / "label.csv").write_text(
        "id\tquery_id\tproduct_id\tlabel\n0\t0\t10\tExact\n1\t0\t11\tIrrelevant\n2\t1\t12\tExact\n3\t1\t11\tBogus\n",
        encoding="utf-8",
    )


def test_loader_keeps_only_known_labels_and_builds_product_text(tmp_path: Path) -> None:
    _write(tmp_path)
    pairs = load_wands_pairs(tmp_path)
    assert [(p.query, p.human) for p in pairs] == [("blue sofa", "Exact"), ("blue sofa", "Irrelevant"), ("lamp", "Exact")]
    assert product_text({"product_name": "n", "product_class": "c", "product_description": "d", "product_features": ""}) == "n | c | d"


def test_claude_needs_confirmation_and_exactly_one_backend_is_required(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path)
    out = tmp_path / "r.json"
    assert main(["--data", str(tmp_path), "--out", str(out), "--claude-cli", "haiku"]) == 2
    assert "confirm-live" in capsys.readouterr().out
    assert main(["--data", str(tmp_path), "--out", str(out)]) == 2
    assert main(["--data", str(tmp_path), "--out", str(out), "--local"]) == 2
    assert not out.exists()


def test_end_to_end_report_with_a_fake_backend(tmp_path: Path) -> None:
    _write(tmp_path)
    out = tmp_path / "report.json"
    code = main(
        ["--data", str(tmp_path), "--out", str(out), "--local", "--model", "fake", "--per-class", "5"],
        local_factory=FakeBackend,  # type: ignore[arg-type]
        printer=lambda _m: None,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0 and report["pairs_sent"] == 3 and report["pairs_answered"] == 3
    assert report["accuracy"] == 1.0 and report["judge"]["model"] == "fake"
    assert "dataset" in report and report["scope"].startswith("WANDS")
