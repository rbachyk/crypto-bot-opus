"""Instance isolation, client-order-ID ownership, and run determinism."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import (
    AuditEvent,
    ClosedTrade,
    Fill,
    Order,
    Position,
    RiskDecision,
    StrategyDecision,
)
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.safety.ownership import OrderOwnershipError
from tests.execution.helpers import (
    OneShotStrategy,
    long_signal,
    make_runner,
    winning_long_candles,
)

_TABLES = [Order, Fill, Position, ClosedTrade, StrategyDecision, RiskDecision, AuditEvent]


def _all(session: Session, model: type) -> list:
    return list(session.scalars(select(model)).all())


def test_all_records_carry_opus_instance_id(session: Session) -> None:
    make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal())).run(
        winning_long_candles()
    )
    for model in _TABLES:
        rows = _all(session, model)
        assert rows, f"expected {model.__name__} rows"
        assert all(r.bot_instance_id == "opus" for r in rows)


def test_simulated_client_order_ids_use_cbot_opus(session: Session) -> None:
    make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal())).run(
        winning_long_candles()
    )
    orders = _all(session, Order)
    assert orders
    assert all(o.client_order_id.startswith("CBOT_OPUS-") for o in orders)


def test_recorder_refuses_foreign_prefix_orders(session: Session) -> None:
    recorder = OperationalRecorder(session, trading_mode="paper")
    assert recorder.manages("CBOT_OPUS-1") is True
    assert recorder.manages("CBOT_CODEX-1") is False
    assert recorder.manages("CBOT_CLAUDE-1") is False

    from decimal import Decimal

    for foreign in ("CBOT_CODEX-1", "CBOT_CLAUDE-1"):
        with pytest.raises(OrderOwnershipError):
            recorder.record_order(
                client_order_id=foreign,
                symbol="ETHUSDT",
                side="buy",
                order_type="market",
                status="filled",
                quantity=Decimal("0.1"),
            )


def test_run_is_deterministic_on_fixture_data(session: Session) -> None:
    candles = winning_long_candles()
    r1 = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal())).run(
        candles
    )
    r2 = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal())).run(
        candles
    )
    assert r1.to_dict() == r2.to_dict()
