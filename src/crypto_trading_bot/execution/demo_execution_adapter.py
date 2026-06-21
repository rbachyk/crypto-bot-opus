"""Demo execution adapter (P2P).

The canonical demo runner depends on this small protocol, not on the Bybit client directly, so the
decision -> risk -> execution path is unit-tested with an in-memory fake (no network, no keys, no
orders). The real :class:`~crypto_trading_bot.exchange.bybit.demo.BybitDemoExecutionClient` already
satisfies it structurally.

Demo only. An adapter must never reach Bybit mainnet - the real client enforces the demo base URL
and refuses a mainnet host; the fake places nothing anywhere.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from crypto_trading_bot.domain.enums import ExecState, PositionSide
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition
from crypto_trading_bot.safety.ownership import assert_owned_client_order_id


@runtime_checkable
class DemoExecutionAdapter(Protocol):
    """The minimal demo-execution surface the canonical demo runner needs (demo orders only)."""

    def place_order(
        self,
        *,
        symbol: str,
        side: PositionSide | str,
        qty: Decimal,
        client_order_id: str,
        order_type: str = "Market",
        price: Decimal | None = None,
        reduce_only: bool = False,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
        time_in_force: str | None = None,
    ) -> ExchangeOrder: ...

    def get_positions(self, *, symbol: str | None = None) -> list[ExchangePosition]: ...

    def get_wallet_balance(self, *, account_type: str = "UNIFIED") -> dict[str, Any]: ...

    def cancel_order(self, *, symbol: str, client_order_id: str) -> dict[str, Any]: ...


class FakeDemoExecutionAdapter:
    """In-memory demo adapter for tests: records orders, never touches the network.

    Enforces the same client-order-id ownership rule as the real client, so a foreign-prefix order
    raises here too.
    """

    def __init__(
        self,
        *,
        order_prefix: str = "CBOT_OPUS",
        positions: list[ExchangePosition] | None = None,
        wallet_equity: Decimal = Decimal("100"),
    ) -> None:
        self.order_prefix = order_prefix
        self._positions = list(positions or [])
        self._wallet_equity = wallet_equity
        self.placed_orders: list[dict[str, Any]] = []
        self.cancelled: list[str] = []

    def place_order(
        self,
        *,
        symbol: str,
        side: PositionSide | str,
        qty: Decimal,
        client_order_id: str,
        order_type: str = "Market",
        price: Decimal | None = None,
        reduce_only: bool = False,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
        time_in_force: str | None = None,
    ) -> ExchangeOrder:
        assert_owned_client_order_id(client_order_id, self.order_prefix)
        side_str = side.value if isinstance(side, PositionSide) else str(side)
        record = {
            "symbol": symbol, "side": side_str, "qty": qty,
            "client_order_id": client_order_id, "order_type": order_type,
            "stop_loss": stop_loss, "take_profit": take_profit, "reduce_only": reduce_only,
        }
        self.placed_orders.append(record)
        return ExchangeOrder(
            client_order_id=client_order_id, exchange_order_id=f"fake-{len(self.placed_orders)}",
            symbol=symbol, side=side_str, order_type=order_type, quantity=qty,
            filled_quantity=Decimal("0"), avg_price=None, status=ExecState.acknowledged,
            reduce_only=reduce_only, raw={"fake": True},
        )

    def get_positions(self, *, symbol: str | None = None) -> list[ExchangePosition]:
        if symbol is None:
            return list(self._positions)
        return [p for p in self._positions if p.symbol == symbol]

    def get_wallet_balance(self, *, account_type: str = "UNIFIED") -> dict[str, Any]:
        return {"result": {"list": [{"totalEquity": str(self._wallet_equity)}]}}

    def cancel_order(self, *, symbol: str, client_order_id: str) -> dict[str, Any]:
        assert_owned_client_order_id(client_order_id, self.order_prefix)
        self.cancelled.append(client_order_id)
        return {"cancelled": client_order_id}
