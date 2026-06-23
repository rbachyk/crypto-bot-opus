"""Candidate generation independently labels EVERY valid candidate (ML-dataset fix, §11-§12).

Before this fix only EXECUTED candidates carried an outcome, so a 50-symbol run (capped at a few
open positions) produced almost no labelled rows and ML training failed fast on an executed-only,
selection-biased subset. Now every valid candidate is labelled by independent forward simulation;
hard-gate-rejected (invalid) candidates are never labelled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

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


def test_hard_gate_rejected_candidates_are_never_labelled() -> None:
    sink = ListCandidateSink()
    sink.record(_candidate("ok", SelectionStatus.rejected_by_rules))
    sink.record(_candidate("bad", SelectionStatus.rejected_hard_gate, reason="missing_stop"))
    _label_all_candidates(sink, _candles())
    # The invalid (hard-gate) candidate stays unlabelled; the filtered-but-valid one is labelled.
    assert "ok" in sink.outcomes and "bad" not in sink.outcomes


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


def test_leakage_check_still_flags_labelled_hard_gate_candidate() -> None:
    cands = [_candidate("bad", SelectionStatus.rejected_hard_gate, reason="x")]
    outcomes = {"bad": CandidateOutcome(Decimal("2"), Decimal("2"), Decimal("0"), False, True, 1)}
    report = validate_outcome_labels(cands, outcomes)
    assert report["label_leakage_check_passed"] is False
    assert report["rejected_marked_executed"] == ["bad"]
