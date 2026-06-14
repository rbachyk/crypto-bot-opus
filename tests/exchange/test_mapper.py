"""Bybit response → domain mapping and status normalization."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.domain.enums import ExecState
from crypto_trading_bot.exchange.bybit.mapper import (
    map_execution,
    map_order,
    map_order_status,
    map_position,
)


def test_status_mapping() -> None:
    assert map_order_status("New") is ExecState.acknowledged
    assert map_order_status("PartiallyFilled") is ExecState.partially_filled
    assert map_order_status("Filled") is ExecState.filled
    assert map_order_status("Cancelled") is ExecState.cancelled
    assert map_order_status("Rejected") is ExecState.rejected
    assert map_order_status("WeirdNewStatus") is ExecState.unknown_requires_reconciliation
    assert map_order_status(None) is ExecState.unknown_requires_reconciliation


def test_map_order() -> None:
    row = {
        "orderId": "EX1",
        "orderLinkId": "CBOT_OPUS-1",
        "symbol": "ETHUSDT",
        "side": "Buy",
        "orderType": "Market",
        "qty": "0.10",
        "cumExecQty": "0.04",
        "avgPrice": "2000.5",
        "orderStatus": "PartiallyFilled",
        "reduceOnly": False,
    }
    order = map_order(row)
    assert order.client_order_id == "CBOT_OPUS-1"
    assert order.exchange_order_id == "EX1"
    assert order.quantity == Decimal("0.10")
    assert order.filled_quantity == Decimal("0.04")
    assert order.avg_price == Decimal("2000.5")
    assert order.status is ExecState.partially_filled


def test_map_order_handles_empty_avg_price() -> None:
    order = map_order(
        {"orderLinkId": "CBOT_OPUS-2", "qty": "1", "avgPrice": "", "orderStatus": "New"}
    )
    assert order.avg_price is None
    assert order.filled_quantity == Decimal("0")


def test_map_position() -> None:
    pos = map_position(
        {
            "symbol": "ETHUSDT",
            "side": "Buy",
            "size": "0.2",
            "avgPrice": "1990",
            "unrealisedPnl": "1.5",
        }
    )
    assert pos.is_open is True
    assert pos.size == Decimal("0.2")
    assert pos.entry_price == Decimal("1990")
    flat = map_position({"symbol": "ETHUSDT", "side": "", "size": "0"})
    assert flat.is_open is False


def test_map_execution() -> None:
    fill = map_execution(
        {
            "orderLinkId": "CBOT_OPUS-1",
            "orderId": "EX1",
            "execId": "X1",
            "symbol": "ETHUSDT",
            "side": "Buy",
            "execPrice": "2001",
            "execQty": "0.04",
            "execFee": "0.001",
        }
    )
    assert fill.exec_id == "X1"
    assert fill.price == Decimal("2001")
    assert fill.fee == Decimal("0.001")
