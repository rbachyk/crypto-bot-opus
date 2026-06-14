"""Map Bybit v5 responses into internal domain views and normalized states."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.enums import ExecState

# Bybit ``orderStatus`` -> internal :class:`ExecState`.
_STATUS_MAP: dict[str, ExecState] = {
    "Created": ExecState.acknowledged,
    "New": ExecState.acknowledged,
    "Untriggered": ExecState.acknowledged,
    "Triggered": ExecState.acknowledged,
    "PartiallyFilled": ExecState.partially_filled,
    "Filled": ExecState.filled,
    "Cancelled": ExecState.cancelled,
    "PartiallyFilledCanceled": ExecState.cancelled,
    "Deactivated": ExecState.cancelled,
    "Rejected": ExecState.rejected,
}


def map_order_status(status: str | None) -> ExecState:
    if not status:
        return ExecState.unknown_requires_reconciliation
    return _STATUS_MAP.get(status, ExecState.unknown_requires_reconciliation)


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


@dataclass(frozen=True)
class ExchangeOrder:
    client_order_id: str
    exchange_order_id: str | None
    symbol: str
    side: str
    order_type: str
    quantity: Decimal | None
    filled_quantity: Decimal
    avg_price: Decimal | None
    status: ExecState
    reduce_only: bool = False
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ExchangePosition:
    symbol: str
    side: str  # "Buy" | "Sell" | "" (flat)
    size: Decimal
    entry_price: Decimal | None
    unrealized_pnl: Decimal | None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_open(self) -> bool:
        return self.size > 0


@dataclass(frozen=True)
class ExchangeFill:
    client_order_id: str | None
    exchange_order_id: str | None
    exec_id: str | None
    symbol: str
    side: str
    price: Decimal | None
    quantity: Decimal | None
    fee: Decimal | None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


def map_order(data: dict[str, Any]) -> ExchangeOrder:
    return ExchangeOrder(
        client_order_id=str(data.get("orderLinkId") or ""),
        exchange_order_id=str(data.get("orderId")) if data.get("orderId") else None,
        symbol=str(data.get("symbol") or ""),
        side=str(data.get("side") or ""),
        order_type=str(data.get("orderType") or ""),
        quantity=_dec(data.get("qty")),
        filled_quantity=_dec(data.get("cumExecQty")) or Decimal("0"),
        avg_price=_dec(data.get("avgPrice")),
        status=map_order_status(data.get("orderStatus")),
        reduce_only=bool(data.get("reduceOnly", False)),
        raw=data,
    )


def map_position(data: dict[str, Any]) -> ExchangePosition:
    return ExchangePosition(
        symbol=str(data.get("symbol") or ""),
        side=str(data.get("side") or ""),
        size=_dec(data.get("size")) or Decimal("0"),
        entry_price=_dec(data.get("avgPrice")),
        unrealized_pnl=_dec(data.get("unrealisedPnl")),
        raw=data,
    )


def map_execution(data: dict[str, Any]) -> ExchangeFill:
    return ExchangeFill(
        client_order_id=str(data.get("orderLinkId")) if data.get("orderLinkId") else None,
        exchange_order_id=str(data.get("orderId")) if data.get("orderId") else None,
        exec_id=str(data.get("execId")) if data.get("execId") else None,
        symbol=str(data.get("symbol") or ""),
        side=str(data.get("side") or ""),
        price=_dec(data.get("execPrice")),
        quantity=_dec(data.get("execQty")),
        fee=_dec(data.get("execFee")),
        raw=data,
    )
