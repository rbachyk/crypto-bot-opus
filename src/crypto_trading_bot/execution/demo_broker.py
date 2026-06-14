"""Bybit **demo** execution broker (Phase 8).

Turns a risk-approved :class:`OrderIntent` into a demo order on Bybit, persisting
operational records and enforcing the safety invariants:

* **Ownership** — only manages ``CBOT_OPUS``-prefixed client-order-IDs.
* **Idempotency** — the client-order-ID is the idempotency key; a duplicate is not
  re-placed.
* **Emergency stop** — blocks new orders.
* **No exchange errors swallowed** — failures map to ``failed`` + an audit event.

Flow: strategy → risk approval → order intent → **this broker** → reconciliation.
Strategies never call the exchange directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from crypto_trading_bot.domain.enums import ExecState, OrderSide, PositionSide
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.exchange.bybit.errors import BybitError
from crypto_trading_bot.execution.models import OrderIntent
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.safety.ownership import (
    assert_owned_client_order_id,
    build_client_order_id,
    owns_client_order_id,
)

_log = get_logger("execution.demo_broker")


def _entry_order_side(side: PositionSide) -> str:
    return OrderSide.buy.value if side == PositionSide.long else OrderSide.sell.value


@dataclass(frozen=True)
class OrderResult:
    client_order_id: str
    placed: bool
    state: ExecState
    exchange_order_id: str | None = None
    order_id: str | None = None  # internal DB id
    reason: str | None = None


@dataclass(frozen=True)
class FlattenResult:
    cancelled_orders: list[str] = field(default_factory=list)
    closed_positions: list[str] = field(default_factory=list)
    ignored_foreign_orders: list[str] = field(default_factory=list)


class DemoBroker:
    def __init__(
        self,
        client: BybitDemoExecutionClient,
        recorder: OperationalRecorder,
        *,
        bot_instance_id: str = "opus",
        order_prefix: str = "CBOT_OPUS",
    ) -> None:
        self.client = client
        self.recorder = recorder
        self.bot_instance_id = bot_instance_id
        self.order_prefix = order_prefix
        self._flatten_seq = 0

    # ---------------------------------------------------------------- place
    def place_intent(
        self,
        intent: OrderIntent,
        *,
        emergency_stop_active: bool = False,
        reduce_only: bool = False,
    ) -> OrderResult:
        # Defense in depth: never manage a foreign-prefix client-order-ID.
        assert_owned_client_order_id(intent.client_order_id, self.order_prefix)

        if emergency_stop_active:
            self.recorder.record_audit(
                event_type="demo_order_blocked",
                message="emergency stop blocked a new demo order",
                severity="critical",
                context={"client_order_id": intent.client_order_id, "symbol": intent.symbol},
            )
            return OrderResult(
                client_order_id=intent.client_order_id,
                placed=False,
                state=ExecState.created,
                reason="emergency_stop_active",
            )

        # Idempotency: do not re-place an order we already submitted.
        existing = self.recorder.orders.get_by_client_order_id(intent.client_order_id)
        if existing is not None:
            return OrderResult(
                client_order_id=intent.client_order_id,
                placed=False,
                state=_state_of(existing.status),
                exchange_order_id=existing.exchange_order_id,
                order_id=existing.id,
                reason="duplicate_client_order_id",
            )

        order_side = _entry_order_side(intent.side)
        db_order = self.recorder.record_order(
            client_order_id=intent.client_order_id,
            symbol=intent.symbol,
            side=order_side,
            order_type=intent.order_type,
            status=ExecState.submitted.value,
            quantity=intent.quantity,
            price=intent.reference_price if intent.order_type.lower() == "limit" else None,
            stop_price=intent.stop_loss,
            strategy_name=intent.strategy_name,
        )

        try:
            exchange_order = self.client.place_order(
                symbol=intent.symbol,
                side=intent.side,
                qty=intent.quantity,
                client_order_id=intent.client_order_id,
                order_type="Limit" if intent.order_type.lower() == "limit" else "Market",
                price=intent.reference_price if intent.order_type.lower() == "limit" else None,
                reduce_only=reduce_only,
                stop_loss=intent.stop_loss,
                take_profit=intent.take_profit,
            )
        except BybitError as exc:
            self.recorder.orders.update(db_order, status=ExecState.failed.value)
            self.recorder.record_audit(
                event_type="demo_order_failed",
                message=f"demo order failed: {exc}",
                severity="error",
                context={"client_order_id": intent.client_order_id, "symbol": intent.symbol},
            )
            _log.error(
                "demo_order_failed",
                bot_instance_id=self.bot_instance_id,
                client_order_id=intent.client_order_id,
                symbol=intent.symbol,
            )
            return OrderResult(
                client_order_id=intent.client_order_id,
                placed=False,
                state=ExecState.failed,
                order_id=db_order.id,
                reason=str(exc),
            )

        self.recorder.orders.update(
            db_order,
            status=exchange_order.status.value,
            exchange_order_id=exchange_order.exchange_order_id,
        )
        self.recorder.record_audit(
            event_type="demo_order_placed",
            message="demo order placed",
            context={
                "client_order_id": intent.client_order_id,
                "exchange_order_id": exchange_order.exchange_order_id,
                "symbol": intent.symbol,
            },
        )
        _log.info(
            "demo_order_placed",
            bot_instance_id=self.bot_instance_id,
            client_order_id=intent.client_order_id,
            exchange_order_id=exchange_order.exchange_order_id,
            symbol=intent.symbol,
        )
        return OrderResult(
            client_order_id=intent.client_order_id,
            placed=True,
            state=exchange_order.status,
            exchange_order_id=exchange_order.exchange_order_id,
            order_id=db_order.id,
        )

    # --------------------------------------------------------------- cancel
    def cancel(self, *, symbol: str, client_order_id: str) -> dict[str, Any]:
        # Refuse to cancel foreign-prefix orders.
        assert_owned_client_order_id(client_order_id, self.order_prefix)
        result = self.client.cancel_order(symbol=symbol, client_order_id=client_order_id)
        existing = self.recorder.orders.get_by_client_order_id(client_order_id)
        if existing is not None:
            self.recorder.orders.update(existing, status=ExecState.cancel_requested.value)
        self.recorder.record_audit(
            event_type="demo_order_cancel_requested",
            message="demo order cancel requested",
            context={"client_order_id": client_order_id, "symbol": symbol},
        )
        return result

    # -------------------------------------------------------------- flatten
    def flatten(self, *, symbols: list[str], reduce_only: bool = True) -> FlattenResult:
        """Emergency flatten: cancel Opus-owned open orders and close positions.

        Only orders carrying this instance's prefix are cancelled; foreign-prefix
        orders are recorded and **left untouched**. NOTE: Bybit positions are
        account-level per symbol and cannot be attributed to a client-order-ID
        prefix — closing a position closes the whole symbol position. Clean A/B/C
        comparison therefore requires separate demo accounts/subaccounts.
        """
        cancelled: list[str] = []
        closed: list[str] = []
        ignored: list[str] = []

        for symbol in symbols:
            for order in self.client.get_open_orders(symbol=symbol):
                if owns_client_order_id(order.client_order_id, self.order_prefix):
                    self.client.cancel_order(symbol=symbol, client_order_id=order.client_order_id)
                    cancelled.append(order.client_order_id)
                else:
                    ignored.append(order.client_order_id)

            for position in self.client.get_positions(symbol=symbol):
                if not position.is_open:
                    continue
                close_side = PositionSide.short if position.side == "Buy" else PositionSide.long
                self._flatten_seq += 1
                coid = build_client_order_id(
                    self.order_prefix, f"flatten-{symbol}-{self._flatten_seq}"
                )
                self.client.place_order(
                    symbol=symbol,
                    side=close_side,
                    qty=position.size,
                    client_order_id=coid,
                    order_type="Market",
                    reduce_only=reduce_only,
                )
                closed.append(symbol)

        self.recorder.record_audit(
            event_type="demo_flatten",
            message="emergency flatten executed (Opus-owned only)",
            severity="warning",
            context={
                "cancelled": len(cancelled),
                "closed_positions": len(closed),
                "ignored_foreign_orders": len(ignored),
            },
        )
        return FlattenResult(
            cancelled_orders=cancelled,
            closed_positions=closed,
            ignored_foreign_orders=ignored,
        )


def _state_of(status: str) -> ExecState:
    try:
        return ExecState(status)
    except ValueError:
        return ExecState.unknown_requires_reconciliation
