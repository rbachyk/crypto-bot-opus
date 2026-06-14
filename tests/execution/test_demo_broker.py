"""DemoBroker: place/persist, idempotency, emergency stop, errors, cancel, flatten."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import Order
from crypto_trading_bot.domain.enums import ExecState, PositionSide
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition
from crypto_trading_bot.execution.demo_broker import DemoBroker
from crypto_trading_bot.execution.models import OrderIntent
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.safety.ownership import OrderOwnershipError
from tests.execution.fakes import FakeDemoClient

D = Decimal


def _intent(coid: str = "CBOT_OPUS-1", **over: object) -> OrderIntent:
    base = {
        "client_order_id": coid,
        "symbol": "ETHUSDT",
        "side": PositionSide.long,
        "order_type": "market",
        "quantity": D("0.01"),
        "reference_price": D("2000"),
        "stop_loss": D("1980"),
        "take_profit": D("2040"),
        "strategy_name": "t",
        "rationale": "t",
    }
    base.update(over)
    return OrderIntent(**base)  # type: ignore[arg-type]


def _broker(session: Session, client: FakeDemoClient) -> DemoBroker:
    recorder = OperationalRecorder(session, trading_mode="bybit_demo")
    return DemoBroker(client, recorder)  # type: ignore[arg-type]


def _orders(session: Session) -> list[Order]:
    return list(session.scalars(select(Order)).all())


def test_place_persists_order_under_opus(session: Session) -> None:
    client = FakeDemoClient()
    result = _broker(session, client).place_intent(_intent())
    assert result.placed is True
    assert result.state is ExecState.acknowledged
    assert client.placed == ["CBOT_OPUS-1"]
    orders = _orders(session)
    assert len(orders) == 1
    assert orders[0].bot_instance_id == "opus"
    assert orders[0].client_order_id == "CBOT_OPUS-1"
    assert orders[0].exchange_order_id == "EX-CBOT_OPUS-1"
    assert orders[0].status == ExecState.acknowledged.value


def test_emergency_stop_blocks_new_order(session: Session) -> None:
    client = FakeDemoClient()
    result = _broker(session, client).place_intent(_intent(), emergency_stop_active=True)
    assert result.placed is False
    assert result.reason == "emergency_stop_active"
    assert client.placed == []  # nothing sent to exchange
    assert _orders(session) == []


def test_idempotent_duplicate_not_replaced(session: Session) -> None:
    client = FakeDemoClient()
    broker = _broker(session, client)
    broker.place_intent(_intent())
    again = broker.place_intent(_intent())
    assert again.placed is False
    assert again.reason == "duplicate_client_order_id"
    assert client.placed == ["CBOT_OPUS-1"]  # placed once only


def test_exchange_error_marks_order_failed(session: Session) -> None:
    client = FakeDemoClient()
    client.fail_place = True
    result = _broker(session, client).place_intent(_intent())
    assert result.placed is False
    assert result.state is ExecState.failed
    assert _orders(session)[0].status == ExecState.failed.value


def test_place_refuses_foreign_prefix(session: Session) -> None:
    with pytest.raises(OrderOwnershipError):
        _broker(session, FakeDemoClient()).place_intent(_intent(coid="CBOT_CODEX-1"))


def test_cancel_refuses_foreign_prefix(session: Session) -> None:
    client = FakeDemoClient()
    with pytest.raises(OrderOwnershipError):
        _broker(session, client).cancel(symbol="ETHUSDT", client_order_id="CBOT_CLAUDE-1")
    assert client.cancelled == []


def test_flatten_only_touches_opus_owned(session: Session) -> None:
    client = FakeDemoClient()
    client.open_orders = [
        ExchangeOrder(
            "CBOT_OPUS-a",
            "EXa",
            "ETHUSDT",
            "Buy",
            "Limit",
            D("1"),
            D("0"),
            None,
            ExecState.acknowledged,
        ),
        ExchangeOrder(
            "CBOT_CODEX-z",
            "EXz",
            "ETHUSDT",
            "Buy",
            "Limit",
            D("1"),
            D("0"),
            None,
            ExecState.acknowledged,
        ),
    ]
    client.positions = [ExchangePosition("ETHUSDT", "Buy", D("0.2"), D("2000"), D("0"))]

    result = _broker(session, client).flatten(symbols=["ETHUSDT"])
    assert result.cancelled_orders == ["CBOT_OPUS-a"]
    assert result.ignored_foreign_orders == ["CBOT_CODEX-z"]
    assert result.closed_positions == ["ETHUSDT"]
    # Only the owned order was cancelled; foreign was never sent to cancel.
    assert client.cancelled == ["CBOT_OPUS-a"]
    # A reduce-only close was placed under our own prefix.
    assert any(c.startswith("CBOT_OPUS-flatten-") for c in client.placed)
