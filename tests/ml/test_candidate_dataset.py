"""Candidate dataset: persistence mapping for every candidate + independent outcome simulation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.ml.candidate_dataset import candidate_to_event, simulate_candidate_outcome
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _k(i: int, *, open_: str, high: str, low: str, close: str) -> Kline:
    t = _T0 + timedelta(hours=i)
    return Kline(
        exchange=Exchange.bybit, symbol="ETHUSDT", timeframe=Timeframe.h1,
        open_time=t, close_time=t + timedelta(hours=1),
        open=D(open_), high=D(high), low=D(low), close=D(close), volume=D("1"),
    )


def _cand(**kw: object) -> CandidateSignal:
    base: dict[str, object] = dict(
        candidate_id="cand-1", timestamp=_T0, symbol="ETHUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"),
        stop_loss=D("99"), take_profit=D("103"), planned_rr=D("3"),
    )
    base.update(kw)
    return CandidateSignal(**base)  # type: ignore[arg-type]


def test_event_is_created_for_a_candidate_with_no_outcome_yet() -> None:
    c = _cand()
    c.rules_score = D("0.7")
    event = candidate_to_event(c, bot_instance_id="opus", session_id="s1", trading_mode="backtest")
    assert event.candidate_id == "cand-1" and event.symbol == "ETHUSDT"
    assert event.entry_planned == D("100") and event.stop_planned == D("99")
    assert event.rules_score == D("0.7")
    # Outcome labels stay None until the candidate is independently simulated.
    assert event.outcome_R is None and event.MFE_R is None and event.hit_stop_first is None


def test_rejected_candidate_is_stored_with_its_rejection_reason() -> None:
    c = _cand(active_regime="no_trade_chop")
    c.selection_status = SelectionStatus.rejected_hard_gate.value
    c.hard_rejection_reason = "non_tradeable_regime"
    event = candidate_to_event(c, bot_instance_id="opus")
    assert event.selection_status == "rejected_hard_gate"
    assert event.hard_rejection_reason == "non_tradeable_regime"


def test_winning_candidate_outcome_is_positive_r() -> None:
    c = _cand()
    # Fill at bar0 open=100 (stop 99, target 103); bar1 trades up through the target.
    forward = [
        _k(1, open_="100", high="101", low="99.5", close="100.5"),
        _k(2, open_="101", high="104", low="100.5", close="103.5"),
    ]
    out = simulate_candidate_outcome(c, forward)
    assert out is not None
    assert out.positive_R is True and out.hit_stop_first is False
    assert out.realized_R > 0 and out.MFE_R > 0


def test_losing_candidate_hits_stop_first() -> None:
    c = _cand()
    forward = [
        _k(1, open_="100", high="100.5", low="99.5", close="100"),
        _k(2, open_="100", high="100.2", low="98", close="98.5"),  # low < stop 99 → stop hit
    ]
    out = simulate_candidate_outcome(c, forward)
    assert out is not None
    assert out.hit_stop_first is True and out.realized_R < 0


def test_no_forward_candles_yields_no_outcome() -> None:
    assert simulate_candidate_outcome(_cand(), []) is None


def test_event_with_outcome_fills_label_fields() -> None:
    c = _cand()
    forward = [
        _k(1, open_="100", high="101", low="99.5", close="100.5"),
        _k(2, open_="101", high="104", low="100.5", close="103.5"),
    ]
    out = simulate_candidate_outcome(c, forward)
    assert out is not None
    event = candidate_to_event(c, bot_instance_id="opus", outcome=out)
    assert event.outcome_R == out.realized_R
    assert event.positive_R is True
    assert event.time_to_exit == out.time_to_exit_bars


def test_outcome_is_skipped_when_the_fill_gaps_onto_the_stop() -> None:
    # The next bar OPENS ~at the stop (99) -> realised risk |fill - stop| ~ 0, so R would explode.
    # The entry is un-fillable (you would already be stopped), so the outcome is skipped (None).
    c = _cand(stop_loss=D("99"), take_profit=D("103"))
    forward = [
        _k(1, open_="99.01", high="103.5", low="98.9", close="103.0"),  # fill 99.01, risk 0.01
        _k(2, open_="103", high="104", low="102", close="103.5"),
    ]
    assert simulate_candidate_outcome(c, forward) is None


def test_outcome_is_simulated_when_the_fill_risk_is_normal() -> None:
    c = _cand(stop_loss=D("99"), take_profit=D("103"))
    forward = [
        _k(1, open_="100", high="103.5", low="99.5", close="103.0"),  # fill 100, risk 1.0; hits TP
        _k(2, open_="103", high="104", low="102", close="103.5"),
    ]
    out = simulate_candidate_outcome(c, forward)
    assert out is not None and out.realized_R > 0
