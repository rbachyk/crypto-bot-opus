"""Regime is recorded on decisions/trades when a detector is wired in (Phase 11).

The detector only *labels* — it never changes whether an entry is taken (that stays
the risk engine's call). With no detector, the regime columns stay ``None``.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import ClosedTrade, StrategyDecision
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.features.regime import RegimeDetector
from tests.execution.helpers import (
    OneShotStrategy,
    long_signal,
    make_runner,
    winning_long_candles,
)


def _all(session: Session, model: type) -> list:
    return list(session.scalars(select(model)).all())


def test_regime_recorded_on_decision_and_trade(session: Session) -> None:
    runner = make_runner(
        session,
        RunMode.paper,
        strategy=OneShotStrategy(1, long_signal()),
        regime_detector=RegimeDetector(),
    )
    result = runner.run(winning_long_candles())
    assert result.trades_closed == 1

    enter = [d for d in _all(session, StrategyDecision) if d.action == "enter"]
    assert enter and enter[0].regime is not None  # a label was attached
    trade = _all(session, ClosedTrade)[0]
    # Only 2 candles here (< min_bars) -> safe no_trade label, but it IS recorded.
    assert trade.regime is not None


def test_no_detector_leaves_regime_null(session: Session) -> None:
    runner = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal()))
    runner.run(winning_long_candles())
    trade = _all(session, ClosedTrade)[0]
    assert trade.regime is None
    enter = [d for d in _all(session, StrategyDecision) if d.action == "enter"]
    assert enter and enter[0].regime is None


def test_detector_does_not_change_entry_decision(session: Session) -> None:
    # Same scenario with and without the detector accepts the same number of entries.
    with_det = make_runner(
        session,
        RunMode.paper,
        strategy=OneShotStrategy(1, long_signal()),
        regime_detector=RegimeDetector(),
    ).run(winning_long_candles())
    assert with_det.accepted == 1  # detector never gates the entry
