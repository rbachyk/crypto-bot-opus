"""Reconciliation: compare internal state with the exchange (Phase 8).

Pure comparison functions (testable with fakes) plus a thin DB+exchange wrapper.
Foreign-prefix exchange orders are **flagged and never managed**.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.domain.enums import ExecState
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition
from crypto_trading_bot.execution.state import is_terminal
from crypto_trading_bot.safety.ownership import owns_client_order_id


class ReconcileStatus(StrEnum):
    in_sync = "in_sync"
    partially_filled = "partially_filled"
    filled = "filled"
    cancelled = "cancelled"
    rejected = "rejected"
    unknown_exchange_order = "unknown_exchange_order"  # owned on exchange, not internal
    missing_on_exchange = "missing_on_exchange"  # internal open, not on exchange
    foreign_prefix = "foreign_prefix"  # exchange order from another instance
    position_mismatch = "position_mismatch"
    unknown_requires_reconciliation = "unknown_requires_reconciliation"


@dataclass(frozen=True)
class InternalOrderView:
    client_order_id: str
    state: ExecState


@dataclass(frozen=True)
class ReconcileItem:
    client_order_id: str
    owned: bool
    status: ReconcileStatus
    internal_state: ExecState | None = None
    exchange_state: ExecState | None = None
    detail: str = ""


_EXCHANGE_STATE_TO_STATUS: dict[ExecState, ReconcileStatus] = {
    ExecState.partially_filled: ReconcileStatus.partially_filled,
    ExecState.filled: ReconcileStatus.filled,
    ExecState.cancelled: ReconcileStatus.cancelled,
    ExecState.rejected: ReconcileStatus.rejected,
    ExecState.unknown_requires_reconciliation: ReconcileStatus.unknown_requires_reconciliation,
}


def reconcile_orders(
    internal: list[InternalOrderView],
    exchange: list[ExchangeOrder],
    *,
    prefix: str,
) -> list[ReconcileItem]:
    """Compare internal open orders against exchange open orders by client-order-ID."""
    internal_by_id = {o.client_order_id: o for o in internal}
    items: list[ReconcileItem] = []
    seen_internal: set[str] = set()

    for ex in exchange:
        coid = ex.client_order_id
        if not owns_client_order_id(coid, prefix):
            # Another instance's order — flag and leave untouched.
            items.append(
                ReconcileItem(
                    client_order_id=coid,
                    owned=False,
                    status=ReconcileStatus.foreign_prefix,
                    exchange_state=ex.status,
                    detail="foreign-prefix order: not managed",
                )
            )
            continue
        seen_internal.add(coid)
        internal_order = internal_by_id.get(coid)
        if internal_order is None:
            items.append(
                ReconcileItem(
                    client_order_id=coid,
                    owned=True,
                    status=ReconcileStatus.unknown_exchange_order,
                    exchange_state=ex.status,
                    detail="owned order on exchange with no internal record",
                )
            )
            continue
        if internal_order.state == ex.status:
            status = ReconcileStatus.in_sync
        else:
            status = _EXCHANGE_STATE_TO_STATUS.get(
                ex.status, ReconcileStatus.unknown_requires_reconciliation
            )
        items.append(
            ReconcileItem(
                client_order_id=coid,
                owned=True,
                status=status,
                internal_state=internal_order.state,
                exchange_state=ex.status,
            )
        )

    # Internal open orders not present on the exchange.
    for coid, internal_order in internal_by_id.items():
        if coid in seen_internal or is_terminal(internal_order.state):
            continue
        items.append(
            ReconcileItem(
                client_order_id=coid,
                owned=True,
                status=ReconcileStatus.missing_on_exchange,
                internal_state=internal_order.state,
                detail="internal open order not found on exchange",
            )
        )
    return items


@dataclass(frozen=True)
class PositionMismatch:
    symbol: str
    internal_size: Decimal
    exchange_size: Decimal


def reconcile_positions(
    internal: dict[str, Decimal], exchange: list[ExchangePosition]
) -> list[PositionMismatch]:
    """Return per-symbol size mismatches between internal and exchange positions."""
    exchange_by_symbol = {p.symbol: p.size for p in exchange}
    symbols = set(internal) | set(exchange_by_symbol)
    mismatches: list[PositionMismatch] = []
    for symbol in sorted(symbols):
        internal_size = internal.get(symbol, Decimal("0"))
        exchange_size = exchange_by_symbol.get(symbol, Decimal("0"))
        if internal_size != exchange_size:
            mismatches.append(PositionMismatch(symbol, internal_size, exchange_size))
    return mismatches


@dataclass(frozen=True)
class ReconcileReport:
    orders: list[ReconcileItem] = field(default_factory=list)
    position_mismatches: list[PositionMismatch] = field(default_factory=list)

    @property
    def has_discrepancies(self) -> bool:
        non_ok = {ReconcileStatus.in_sync}
        return any(i.status not in non_ok for i in self.orders) or bool(self.position_mismatches)
