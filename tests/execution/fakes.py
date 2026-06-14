"""In-memory fake of the Bybit demo client for broker/reconciliation tests."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.domain.enums import ExecState, PositionSide
from crypto_trading_bot.exchange.bybit.errors import BybitAPIError
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition


def _bybit_side(side: PositionSide | str) -> str:
    if isinstance(side, PositionSide):
        return "Buy" if side == PositionSide.long else "Sell"
    return "Buy" if str(side).lower() in ("long", "buy") else "Sell"


class FakeDemoClient:
    """Records calls and returns canned responses (no network)."""

    def __init__(self) -> None:
        self.placed: list[str] = []
        self.cancelled: list[str] = []
        self.open_orders: list[ExchangeOrder] = []
        self.positions: list[ExchangePosition] = []
        self.fail_place = False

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
        if self.fail_place:
            raise BybitAPIError(110007, "insufficient balance", path="/v5/order/create")
        self.placed.append(client_order_id)
        return ExchangeOrder(
            client_order_id=client_order_id,
            exchange_order_id=f"EX-{client_order_id}",
            symbol=symbol,
            side=_bybit_side(side),
            order_type=order_type,
            quantity=qty,
            filled_quantity=Decimal("0"),
            avg_price=None,
            status=ExecState.acknowledged,
            reduce_only=reduce_only,
        )

    def cancel_order(self, *, symbol: str, client_order_id: str) -> dict[str, object]:
        self.cancelled.append(client_order_id)
        return {"retCode": 0}

    def get_open_orders(self, *, symbol: str | None = None) -> list[ExchangeOrder]:
        return [o for o in self.open_orders if symbol is None or o.symbol == symbol]

    def get_positions(self, *, symbol: str | None = None) -> list[ExchangePosition]:
        return [p for p in self.positions if symbol is None or p.symbol == symbol]
