"""Candidate-dataset evidence: outcome buckets, label validation, ML readiness, and the CLI."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.ml.candidate_dataset import CandidateOutcome
from crypto_trading_bot.scoring.diagnostics import (
    ML_MIN_CANDIDATES,
    ml_readiness,
    outcome_bucket_report,
    validate_outcome_labels,
)
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _cand(
    cid: str, *, final: str, status: SelectionStatus, reason: str | None = None
) -> CandidateSignal:
    c = CandidateSignal(
        candidate_id=cid, timestamp=_T, symbol="AAAUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
    )
    c.final_score = D(final)
    c.selection_status = status.value
    c.hard_rejection_reason = reason
    return c


def _outcome(r: str, *, stop_first: bool = False) -> CandidateOutcome:
    rv = D(r)
    return CandidateOutcome(
        realized_R=rv, MFE_R=abs(rv), MAE_R=-abs(rv) / 2,
        hit_stop_first=stop_first, positive_R=rv > 0, time_to_exit_bars=5,
    )


# --- label validation --------------------------------------------------------


def test_executed_selected_candidates_receive_labels() -> None:
    cands = [
        _cand("s1", final="0.70", status=SelectionStatus.selected),
        _cand("s2", final="0.68", status=SelectionStatus.selected),
        _cand("r1", final="0.30", status=SelectionStatus.rejected_hard_gate, reason="x"),
    ]
    outcomes = {"s1": _outcome("1.5"), "s2": _outcome("-1.0", stop_first=True)}
    report = validate_outcome_labels(cands, outcomes)
    assert report["executed_selected_candidates"] == 2
    assert report["candidates_with_outcome_labels"] == 2
    assert report["label_leakage_check_passed"] is True


def test_context_rejected_candidate_with_a_stop_may_be_labelled() -> None:
    # CLAUDE.md §11: non-selected/context-rejected candidates ARE labelled (unbiased dataset). A
    # hard-gate candidate that still has valid geometry carrying an independent label isn't leakage.
    cands = [
        _cand("s1", final="0.70", status=SelectionStatus.selected),
        _cand("r1", final="0.30", status=SelectionStatus.rejected_hard_gate, reason="x"),
    ]
    report = validate_outcome_labels(cands, {"s1": _outcome("1.0"), "r1": _outcome("2.0")})
    assert report["label_leakage_check_passed"] is True


def test_labelled_candidate_without_a_stop_is_flagged() -> None:
    # The genuine leak: an outcome attributed to a candidate that has no stop (could never trade).
    c = _cand("s1", final="0.70", status=SelectionStatus.selected)
    c.stop_loss = None
    report = validate_outcome_labels([c], {"s1": _outcome("1.0")})
    assert report["label_leakage_check_passed"] is False
    assert report["labels_without_geometry"] == ["s1"]


# --- outcome bucket diagnostics ---------------------------------------------


def test_score_bucket_diagnostics_include_outcome_metrics() -> None:
    cands = [
        _cand("a", final="0.70", status=SelectionStatus.selected),
        _cand("b", final="0.72", status=SelectionStatus.selected),
        _cand("c", final="0.30", status=SelectionStatus.rejected_hard_gate, reason="x"),
    ]
    outcomes = {"a": _outcome("2.0"), "b": _outcome("-1.0", stop_first=True)}
    report = outcome_bucket_report(cands, outcomes)
    top = report["0.66-0.75"]
    assert top["candidate_count"] == 2 and top["labeled_count"] == 2
    assert top["avg_outcome_R"] == 0.5  # mean(2.0, -1.0)
    assert top["positive_R_rate"] == 0.5 and top["stop_first_rate"] == 0.5
    # Unlabeled bucket has None metrics, not a crash.
    assert report["0.00-0.40"]["avg_outcome_R"] is None


# --- ML readiness gate -------------------------------------------------------


def _passing_metrics() -> dict[str, object]:
    return {
        "total_candidates": 5000,
        "executed_selected_candidates": 400,
        "candidates_with_outcome_labels": 400,
        "eligible_symbols": 50,
        "date_range_days": 45.0,
        "label_leakage_check_passed": True,
        "historical_data_quality_passed": True,
    }


def test_ml_readiness_is_false_when_candidate_count_too_low() -> None:
    metrics = _passing_metrics()
    metrics["total_candidates"] = ML_MIN_CANDIDATES - 1
    out = ml_readiness(**metrics)  # type: ignore[arg-type]
    assert out["ml_ready"] is False
    assert any("total_candidates" in b for b in out["ml_blockers"])  # type: ignore[union-attr]


def test_ml_readiness_is_true_when_all_gates_pass() -> None:
    out = ml_readiness(**_passing_metrics())  # type: ignore[arg-type]
    assert out["ml_ready"] is True
    assert out["ml_blockers"] == []


# --- dataset CLI -------------------------------------------------------------


def test_candidate_dataset_cli_writes_csv_and_json_report(tmp_path: Path) -> None:
    from scripts.run_candidate_dataset import main

    csv_path = tmp_path / "events.csv"
    report_path = tmp_path / "report.json"
    rc = main([
        "--bars", "400", "--symbols", "3",
        "--output", str(csv_path), "--report", str(report_path),
    ])
    assert rc == 0 and csv_path.exists() and report_path.exists()
    report = json.loads(report_path.read_text())
    for section in (
        "total_candidates", "selected_candidates", "rejected_candidates",
        "executed_selected_candidates", "candidates_with_outcome_labels",
        "candidate_count_by_symbol", "candidate_count_by_strategy_module",
        "candidate_count_by_active_regime", "selected_count_by_active_regime",
        "rejection_reason_counts", "score_distribution", "setup_quality_distribution",
        "regime_confidence_distribution", "score_bucket_outcome_metrics",
        "outcome_label_validation", "ml_readiness", "timeframe_data_quality",
        "historical_data_quality_summary",
    ):
        assert section in report, section
    # A tiny fixture is honestly not ML-ready.
    assert report["ml_readiness"]["ml_ready"] is False


def test_dataset_scripts_make_no_live_exchange_calls() -> None:
    # Static guarantee: the offline dataset/validation scripts never import a live exchange client.
    for script in ("run_candidate_dataset.py", "validate_historical_data.py"):
        src = (Path("scripts") / script).read_text()
        assert "exchange.bybit" not in src
        assert "BybitPublicMarketData" not in src and "BybitDemoExecutionClient" not in src
        assert "websocket" not in src.lower() and "requests" not in src
