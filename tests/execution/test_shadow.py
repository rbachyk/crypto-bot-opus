"""Shadow mode: theoretical intents + decisions, no fills/positions."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import (
    ClosedTrade,
    Fill,
    Order,
    Position,
    RiskDecision,
    StrategyDecision,
)
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.risk.models import MarketConditions
from tests.execution.helpers import (
    OneShotStrategy,
    long_signal,
    make_runner,
    winning_long_candles,
)

D = Decimal


def _all(session: Session, model: type) -> list:
    return list(session.scalars(select(model)).all())


def test_shadow_creates_intent_but_no_real_orders(session: Session) -> None:
    runner = make_runner(session, RunMode.shadow, strategy=OneShotStrategy(1, long_signal()))
    result = runner.run(winning_long_candles())

    assert result.accepted == 1
    orders = _all(session, Order)
    assert len(orders) == 1
    assert orders[0].status == "intent"  # theoretical, never sent
    assert orders[0].trading_mode == "shadow"
    # No execution happened: no fills, no positions.
    assert _all(session, Fill) == []
    assert _all(session, Position) == []


def test_shadow_records_accepted_decision(session: Session) -> None:
    runner = make_runner(session, RunMode.shadow, strategy=OneShotStrategy(1, long_signal()))
    runner.run(winning_long_candles())
    risk = _all(session, RiskDecision)
    assert len(risk) == 1 and risk[0].approved is True
    assert any(d.action == "enter" for d in _all(session, StrategyDecision))


def test_shadow_records_theoretical_closed_trade(session: Session) -> None:
    runner = make_runner(session, RunMode.shadow, strategy=OneShotStrategy(1, long_signal()))
    runner.run(winning_long_candles())
    trades = _all(session, ClosedTrade)
    assert len(trades) == 1
    assert trades[0].trading_mode == "shadow"


def test_shadow_records_rejected_decision_with_reason(session: Session) -> None:
    runner = make_runner(
        session,
        RunMode.shadow,
        strategy=OneShotStrategy(1, long_signal()),
        market=MarketConditions(emergency_stop_active=True),
    )
    result = runner.run(winning_long_candles())
    assert result.rejected >= 1
    risk = _all(session, RiskDecision)
    assert risk[0].approved is False
    assert risk[0].reject_reason == "emergency_stop_active"
    assert _all(session, Order) == []  # not even an intent when rejected


def test_shadow_records_no_trade_decisions(session: Session) -> None:
    # A strategy that never fires -> every flat bar is an observable no-trade.
    runner = make_runner(session, RunMode.shadow, strategy=OneShotStrategy(999, long_signal()))
    result = runner.run(winning_long_candles())
    assert result.no_trade >= 1
    assert any(d.action == "no_trade" for d in _all(session, StrategyDecision))
