"""Candidate generation independently labels EVERY valid candidate (ML-dataset fix, §11-§12).

Before this fix only EXECUTED candidates carried an outcome, so a 50-symbol run (capped at a few
open positions) produced almost no labelled rows and ML training failed fast on an executed-only,
selection-biased subset. Now every valid candidate is labelled by independent forward simulation;
hard-gate-rejected (invalid) candidates are never labelled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import CandidateOutcome, ListCandidateSink
from crypto_trading_bot.research.steps import _label_all_candidates
from crypto_trading_bot.scoring.diagnostics import validate_outcome_labels
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    ScoreComponents,
    SelectionStatus,
)
from crypto_trading_bot.strategies.base import SignalType

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _candle(i: int, close: float) -> Kline:
    t = _T0 + timedelta(minutes=i)
    c = Decimal(str(close))
    return Kline(
        exchange=Exchange.bybit, symbol="BTCUSDT", timeframe=Timeframe.m1,
        open_time=t, close_time=t + timedelta(minutes=1),
        open=c, high=c * Decimal("1.01"), low=c * Decimal("0.99"), close=c, volume=Decimal("1"),
    )


def _candidate(cid: str, status: SelectionStatus, *, reason: str | None = None) -> CandidateSignal:
    return CandidateSignal(
        candidate_id=cid, timestamp=_T0, symbol="BTCUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=Decimal("100"), stop_loss=Decimal("98"),
        take_profit=Decimal("106"), planned_rr=Decimal("3"), risk_distance_pct=Decimal("0.02"),
        rules_score=Decimal("0.6"), components=ScoreComponents(),
        selection_status=status.value, hard_rejection_reason=reason,
    )


def _candles() -> dict[str, list[Kline]]:
    # A rising series after the decision bar so a long candidate reaches its target (a real label).
    return {"BTCUSDT": [_candle(i, 100 + i) for i in range(1, 40)]}


def test_non_executed_valid_candidates_are_labelled() -> None:
    sink = ListCandidateSink()
    for cid, status in [
        ("sel", SelectionStatus.selected),
        ("by_rules", SelectionStatus.rejected_by_rules),
        ("by_score", SelectionStatus.rejected_by_score),
        ("skipped", SelectionStatus.skipped_lower_ranked),
    ]:
        sink.record(_candidate(cid, status))
    _label_all_candidates(sink, _candles())
    # Every valid candidate - selected OR filtered/skipped - now carries an independent label.
    assert set(sink.outcomes) == {"sel", "by_rules", "by_score", "skipped"}


def test_context_rejected_candidates_with_geometry_are_labelled() -> None:
    # A hard-gate rejection for CONTEXT (weak RS, out-of-band) leaves valid geometry -> still a real
    # counterfactual, so it IS labelled (CLAUDE.md §11: label selected AND non-selected candidates).
    sink = ListCandidateSink()
    sink.record(_candidate("by_rules", SelectionStatus.rejected_by_rules))
    sink.record(_candidate("hard_ctx", SelectionStatus.rejected_hard_gate, reason="weak_rs"))
    _label_all_candidates(sink, _candles())
    assert "by_rules" in sink.outcomes and "hard_ctx" in sink.outcomes


def test_candidates_without_a_stop_are_not_labelled() -> None:
    # Only a candidate that genuinely cannot be a trade (no stop) is unlabellable.
    sink = ListCandidateSink()
    sink.record(_candidate("ok", SelectionStatus.selected))
    no_stop = _candidate("no_stop", SelectionStatus.selected)
    no_stop.stop_loss = None
    sink.record(no_stop)
    _label_all_candidates(sink, _candles())
    assert "ok" in sink.outcomes and "no_stop" not in sink.outcomes


def test_already_labelled_executed_candidate_is_preserved() -> None:
    sink = ListCandidateSink()
    sink.record(_candidate("exe", SelectionStatus.selected))
    real = CandidateOutcome(
        realized_R=Decimal("0"), MFE_R=Decimal("0.5"), MAE_R=Decimal("-0.2"),
        hit_stop_first=False, positive_R=False, time_to_exit_bars=3,
    )
    sink.update_outcome("exe", real)  # the runner's realised outcome
    _label_all_candidates(sink, _candles())
    assert sink.outcomes["exe"] is real  # not overwritten by the independent simulation


def test_leakage_check_allows_labelled_non_selected_candidates() -> None:
    # The §12 unbiased dataset labels non-selected candidates; that is NOT leakage.
    cands = [
        _candidate("sel", SelectionStatus.selected),
        _candidate("filtered", SelectionStatus.rejected_by_rules),
    ]
    outcomes = {
        "sel": CandidateOutcome(Decimal("1"), Decimal("1"), Decimal("0"), False, True, 2),
        "filtered": CandidateOutcome(Decimal("-1"), Decimal("0"), Decimal("-1"), True, False, 2),
    }
    report = validate_outcome_labels(cands, outcomes)
    assert report["label_leakage_check_passed"] is True


def test_leakage_check_flags_labelled_candidate_without_geometry() -> None:
    # The genuine leak: an outcome attributed to a candidate that has no stop (could never trade).
    bad = _candidate("bad", SelectionStatus.selected)
    bad.stop_loss = None
    outcomes = {"bad": CandidateOutcome(Decimal("2"), Decimal("2"), Decimal("0"), False, True, 1)}
    report = validate_outcome_labels([bad], outcomes)
    assert report["label_leakage_check_passed"] is False
    assert report["labels_without_geometry"] == ["bad"]


def test_candidate_generation_labels_far_more_than_executed(tmp_path: Path) -> None:
    # Regression guard for the executed-only-labelling bug: a real generation run must independently
    # label every valid candidate, not just the handful that were opened, so ML training has data.
    from crypto_trading_bot.research import acquisition as acq
    from crypto_trading_bot.research.steps import Progress, StepContext, step_candidate_generation
    from crypto_trading_bot.research.workflow import new_run

    hist = tmp_path / "hist"
    hist.mkdir()
    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    for s in symbols:
        acq._write_csv(hist / acq.historical_filename(s), acq.synthetic_1m(s, 9000, 0.0003, _T0))
    run = new_run("r", datetime.now(UTC), input_data_path=str(hist), universe_size=3)
    run.selected_symbols = symbols
    ctx = StepContext(artifacts_dir=tmp_path / "runs", historical_dir=hist)
    result = step_candidate_generation(run, ctx, Progress())
    assert result.passed is True

    import csv as _csv
    rows = list(_csv.DictReader((tmp_path / "runs" / run.run_id / "candidate_events.csv").open()))
    labelled = [r for r in rows if (r.get("outcome_R") or "") != ""]
    executed = int(result.summary["executed_selected_candidates"])  # type: ignore[arg-type]
    assert len(rows) > 100  # a real generation run produces many candidates
    # The whole point: labelled rows are the full (unbiased) dataset, not the tiny executed subset.
    assert len(labelled) >= 0.9 * len(rows)
    assert len(labelled) > executed

    # The R-multiple trade-metrics report is produced, with the full metric set grouped by every
    # requested dimension for both populations.
    import json as _json
    assert result.artifacts.get("trade_metrics_report") == "trade_metrics_report.json"
    tm = _json.loads(
        (tmp_path / "runs" / run.run_id / "trade_metrics_report.json").read_text()
    )
    for population in ("executed", "passing"):
        rep = tm[population]
        assert {"by_symbol", "by_strategy", "by_side", "by_day", "by_week", "by_month"} <= set(rep)
        overall = rep["overall"]
        assert {"win_rate", "avg_win_r", "avg_loss_r", "expectancy_r", "profit_factor",
                "avg_mfe_r", "avg_mae_r"} <= set(overall)
    # The passing population (all hard-gate-cleared candidates) is a superset of the executed book.
    assert tm["passing"]["n"] >= tm["executed"]["n"]
    assert set(tm["passing"]["by_symbol"]) <= set(symbols)
