"""Artifact evidence summaries surface the headline a step produced (so the UI need not parse JSON).

Covers the ML training report's nested regime-confidence overlay status (enabled + reason) and the
backtest gate verdict, so the dashboard can show "did RegimeMLConfidenceV1 train, and if not why".
"""

from __future__ import annotations

import pytest

from crypto_trading_bot.research.validation import evidence_summary

pytestmark = pytest.mark.unit


def test_ml_training_summary_flattens_enabled_overlay() -> None:
    report = {
        "model_version": "signal_quality_v1", "oos_score_buckets_ordered": True,
        "regime_confidence_overlay": {"enabled": True, "n_train": 400},
    }
    out = evidence_summary("ml_training_report.json", report)
    assert out is not None
    assert out["oos_score_buckets_ordered"] is True
    assert out["regime_confidence_overlay_enabled"] is True
    assert "regime_confidence_overlay_reason" not in out  # no reason when enabled


def test_ml_training_summary_flattens_disabled_overlay_with_reason() -> None:
    report = {
        "regime_confidence_overlay": {
            "enabled": False, "reason": "insufficient_labeled_rows", "labeled_rows": 12,
        },
    }
    out = evidence_summary("ml_training_report.json", report)
    assert out is not None
    assert out["regime_confidence_overlay_enabled"] is False
    assert out["regime_confidence_overlay_reason"] == "insufficient_labeled_rows"


def test_backtest_gate_summary_surfaces_verdict_and_blockers() -> None:
    report = {
        "backtest_gate_passed": False,
        "backtest_gate_blockers": ["performance_or_value_added_not_passed"],
        "dataset_readiness_passed": True, "performance_passed": False,
    }
    out = evidence_summary("backtest_gate_report.json", report)
    assert out is not None
    assert out["backtest_gate_passed"] is False
    assert out["backtest_gate_blockers"] == ["performance_or_value_added_not_passed"]


def test_summary_is_none_for_unknown_or_non_dict_content() -> None:
    assert evidence_summary("ml_training_report.json", "not a dict") is None
    assert evidence_summary("unknown_artifact.json", {"x": 1}) is None
