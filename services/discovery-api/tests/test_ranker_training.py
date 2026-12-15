from datetime import datetime, timedelta, timezone

import pytest

from app.contracts.discovery import DiscoveryComponentVersion, DiscoveryRequestContext, ImpressionToken
from app.domain.models import ConsentState
from app.events.models import EventType, ImpressionPayload, InteractionEvent
from app.features.materialization import FeatureKind, FeatureRecord
from app.training.examples import CandidatePool, TimeSplitBoundaries, TrainingExampleBuilder
from app.training.ranker import RankerTrainingConfig, train_offline_ranker

UTC = timezone.utc
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _dataset():
    context = DiscoveryRequestContext(tenant_id="tenant-1", principal_id="user-1", request_id="req-1", purpose="recommendation", locale="en-US", device="web")
    token = ImpressionToken.for_context(context, token_id="token-1", issued_at=BASE, expires_at=BASE + timedelta(hours=1), schema_version="v1", components=(DiscoveryComponentVersion(component_type="schema", name="discovery", version="v1", digest="a" * 64),))
    impressions = tuple(
        InteractionEvent(event_id=f"imp-{index}", event_type=EventType.IMPRESSION, tenant_id="tenant-1", user_id="user-1", experience_id=f"item-{index}", request_id="req-1", occurred_at=BASE + timedelta(days=index), synthetic=True, consent_state=ConsentState.PERSONALIZATION_ALLOWED, impression_token=token, payload=ImpressionPayload(position=0, surface="recommendation", source="seed", result_set_id=f"set-{index}"))
        for index in range(3)
    )
    features = tuple(
        FeatureRecord(tenant_id="tenant-1", subject_type=kind, subject_id=subject, feature_version="features-v1", as_of=BASE, source_watermark=BASE, feature_age_seconds=0.0, consent_state=ConsentState.PERSONALIZATION_ALLOWED, synthetic=True, values={"quality": float(index)})
        for index, (kind, subject) in enumerate(((FeatureKind.USER, "user-1"), (FeatureKind.CONTEXT, "user-1"), (FeatureKind.ITEM, "item-0"), (FeatureKind.ITEM, "item-1"), (FeatureKind.ITEM, "item-2")))
    )
    pools = tuple(CandidatePool(tenant_id="tenant-1", user_id="user-1", request_id="req-1", as_of=BASE, candidate_ids=(f"item-{index}",)) for index in range(3))
    # Each request must have a distinct request lineage for the builder; use the first request only.
    impression = impressions[0]
    return TrainingExampleBuilder().build((impression,), features, candidate_pools=(pools[0],), splits=TimeSplitBoundaries(validation_at=BASE + timedelta(days=1), test_at=BASE + timedelta(days=2)))


def test_training_is_repeatable_and_manifest_is_redacted():
    dataset = _dataset()
    config = RankerTrainingConfig(use_lightgbm=False, seed=11)
    first = train_offline_ranker(dataset, config)
    second = train_offline_ranker(dataset, config)
    assert first.manifest.model_dump() == second.manifest.model_dump()
    assert first.manifest.fallback is True
    assert "quality" not in first.manifest.model_dump_json()
    assert first.manifest.artifact_checksum


def test_versions_and_bounds_are_validated():
    dataset = _dataset()
    with pytest.raises(ValueError, match="dataset version"):
        train_offline_ranker(dataset, RankerTrainingConfig(dataset_version="other", use_lightgbm=False))
    with pytest.raises(ValueError, match="max_rows"):
        train_offline_ranker(dataset, RankerTrainingConfig(max_rows=0, use_lightgbm=False))


class _FakeArray:
    def __init__(self, data, dtype):
        self.data, self.dtype = data, dtype
        self.shape = (len(data), len(data[0])) if data and isinstance(data[0], (tuple, list)) else (len(data),)

    def reshape(self, *shape):
        self.shape = shape
        return self


def _install_fakes(monkeypatch):
    """Stub numpy and lightgbm so the test runs without either installed."""
    import sys
    import types

    seen = {}
    np = types.ModuleType("numpy")
    np.float64 = "float64"
    np.asarray = lambda data, dtype=None: _FakeArray(list(data), dtype)
    np.zeros = lambda shape, dtype=None: _FakeArray([(0.0,) * shape[1]] * shape[0], dtype)
    lgb = types.ModuleType("lightgbm")

    class _Booster:
        def feature_importance(self, importance_type="split"):
            return [1.0] * len(seen["names"])

        def predict(self, data):
            seen["predict"] = data
            return [0.25]

    def dataset(features, label=None, feature_name=None, free_raw_data=True):
        seen.update(features=features, label=label, names=feature_name)
        return object()

    lgb.Dataset = dataset
    lgb.train = lambda params, train, num_boost_round=100: _Booster()
    monkeypatch.setitem(sys.modules, "numpy", np)
    monkeypatch.setitem(sys.modules, "lightgbm", lgb)
    return seen


def test_lightgbm_receives_float64_arrays_not_tuples(monkeypatch):
    seen = _install_fakes(monkeypatch)
    result = train_offline_ranker(_dataset(), RankerTrainingConfig(use_lightgbm=True))
    assert result.manifest.trainer == "lightgbm" and not result.manifest.fallback
    rows = seen["features"].shape[0]
    assert seen["features"].dtype == "float64" and isinstance(seen["features"], _FakeArray)
    assert seen["features"].shape == (rows, len(seen["names"]))
    assert seen["label"].dtype == "float64" and seen["label"].shape == (rows,)
    assert all(name.isalnum() for name in seen["names"])
    assert seen["predict"].shape == (1, len(seen["names"]))


def test_fallback_logs_its_reason(monkeypatch, caplog):
    import sys

    monkeypatch.setitem(sys.modules, "lightgbm", None)  # makes `import lightgbm` raise ImportError
    with caplog.at_level("WARNING", logger="app.training.ranker"):
        result = train_offline_ranker(_dataset(), RankerTrainingConfig(use_lightgbm=True))
    assert result.manifest.fallback and result.manifest.fallback_reason == "lightgbm_unavailable"
    assert any("lightgbm_unavailable" in record.getMessage() for record in caplog.records)


def test_real_lightgbm_path_is_used_when_installed():
    pytest.importorskip("numpy")
    pytest.importorskip("lightgbm")
    result = train_offline_ranker(_dataset(), RankerTrainingConfig(use_lightgbm=True, epochs=2))
    assert result.manifest.trainer == "lightgbm" and not result.manifest.fallback
