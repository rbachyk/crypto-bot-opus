"""Paper mode: simulated decisions, orders, fills, positions, trades, P&L."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import (
    AccountSnapshot,
    AuditEvent,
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
    losing_long_candles,
    make_runner,
    winning_long_candles,
)

D = Decimal


def _all(session: Session, model: type) -> list:
    return list(session.scalars(select(model)).all())


def test_paper_creates_full_lifecycle(session: Session) -> None:
    runner = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal()))
    result = runner.run(winning_long_candles())

    assert result.accepted == 1
    assert result.trades_closed == 1

    # Decisions
    strat = _all(session, StrategyDecision)
    assert any(d.action == "enter" for d in strat)
    risk = _all(session, RiskDecision)
    assert len(risk) == 1 and risk[0].approved is True

    # Orders + fills (entry + exit), position, closed trade
    orders = _all(session, Order)
    assert len(orders) == 2
    assert all(o.status == "filled" for o in orders)
    assert len(_all(session, Fill)) == 2
    positions = _all(session, Position)
    assert len(positions) == 1 and positions[0].is_open is False
    trades = _all(session, ClosedTrade)
    assert len(trades) == 1
    # Simulated P&L recorded.
    assert trades[0].net_pnl == result.net_pnl
    assert trades[0].trading_mode == "paper"


def test_paper_records_simulated_pnl_and_account_snapshot(session: Session) -> None:
    runner = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal()))
    runner.run(winning_long_candles())
    snaps = _all(session, AccountSnapshot)
    assert len(snaps) == 1
    assert snaps[0].trading_mode == "paper"


def test_paper_losing_trade_reduces_equity(session: Session) -> None:
    runner = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal()))
    result = runner.run(losing_long_candles())
    assert result.trades_closed == 1
    assert result.ending_equity < result.starting_equity
    trade = _all(session, ClosedTrade)[0]
    assert trade.net_pnl < 0


def test_emergency_stop_blocks_entry(session: Session) -> None:
    runner = make_runner(
        session,
        RunMode.paper,
        strategy=OneShotStrategy(1, long_signal()),
        market=MarketConditions(emergency_stop_active=True),
    )
    result = runner.run(winning_long_candles())
    assert result.accepted == 0
    assert result.emergency_blocks >= 1
    assert _all(session, Order) == []  # no orders created
    assert _all(session, Position) == []
    # A risk rejection was recorded with the reason code.
    risk = _all(session, RiskDecision)
    assert risk and risk[0].approved is False
    assert risk[0].reject_reason == "emergency_stop_active"
    # Audit event emitted.
    assert any(a.event_type == "emergency_stop_block" for a in _all(session, AuditEvent))


def test_paused_entries_block_entry(session: Session) -> None:
    runner = make_runner(
        session,
        RunMode.paper,
        strategy=OneShotStrategy(1, long_signal()),
        market=MarketConditions(new_entries_paused=True),
    )
    result = runner.run(winning_long_candles())
    assert result.accepted == 0
    assert result.paused_blocks >= 1
    assert _all(session, Order) == []
    assert any(a.event_type == "entries_paused_block" for a in _all(session, AuditEvent))


def test_stale_data_blocks_entry(session: Session) -> None:
    runner = make_runner(
        session,
        RunMode.paper,
        strategy=OneShotStrategy(1, long_signal()),
        market=MarketConditions(data_age_seconds=120.0),
    )
    result = runner.run(winning_long_candles())
    assert result.accepted == 0
    assert result.stale_blocks >= 1
    assert _all(session, Order) == []
    risk = _all(session, RiskDecision)
    assert risk[0].reject_reason == "stale_data"


def test_risk_rejection_prevents_simulated_order(session: Session) -> None:
    # An invalid stop (above entry for a long) -> risk rejects -> no order.
    runner = make_runner(
        session, RunMode.paper, strategy=OneShotStrategy(1, long_signal(stop="105"))
    )
    result = runner.run(winning_long_candles())
    assert result.accepted == 0
    assert _all(session, Order) == []
    risk = _all(session, RiskDecision)
    assert risk[0].approved is False
    assert risk[0].reject_reason == "invalid_stop_loss"
