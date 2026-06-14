"""Bybit **demo** execution client (Phase 8).

High-level, authenticated demo/test execution: place/cancel/query orders, fills,
positions, and wallet balance. Demo environment **only** — it refuses a mainnet
environment, uses the demo base URL, and uses demo credentials that are never the
mainnet keys. Cancellation refuses foreign-prefix orders (instance isolation).
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx

from crypto_trading_bot.domain.enums import Environment, ExecState, PositionSide
from crypto_trading_bot.exchange.bybit.errors import BybitAuthError
from crypto_trading_bot.exchange.bybit.mapper import (
    ExchangeFill,
    ExchangeOrder,
    ExchangePosition,
    map_execution,
    map_order,
    map_position,
)
from crypto_trading_bot.exchange.bybit.rest import BybitRestClient
from crypto_trading_bot.safety.ownership import assert_owned_client_order_id

if TYPE_CHECKING:
    from crypto_trading_bot.config.settings import Settings

DEMO_BASE_URL = "https://api-demo.bybit.com"


def bybit_side(side: PositionSide | str) -> str:
    """Map an internal side to Bybit's ``"Buy"``/``"Sell"``."""
    if isinstance(side, PositionSide):
        return "Buy" if side == PositionSide.long else "Sell"
    text = str(side).lower()
    if text in ("long", "buy"):
        return "Buy"
    if text in ("short", "sell"):
        return "Sell"
    raise ValueError(f"unsupported side: {side!r}")


def _rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    return list((data.get("result") or {}).get("list") or [])


class BybitDemoExecutionClient:
    def __init__(
        self,
        rest: BybitRestClient,
        *,
        category: str = "linear",
        order_prefix: str = "CBOT_OPUS",
    ) -> None:
        self.rest = rest
        self.category = category
        self.order_prefix = order_prefix

    @classmethod
    def from_settings(
        cls, settings: Settings, *, http: httpx.Client | None = None
    ) -> BybitDemoExecutionClient:
        # Hard guard: never construct a demo execution client in a mainnet env.
        if settings.environment == Environment.mainnet:
            raise BybitAuthError("demo execution client must not be used in a mainnet environment")
        key, secret = settings.demo_credentials()  # raises if not configured
        rest = BybitRestClient(
            base_url=settings.bybit_demo_base_url,
            api_key=key,
            api_secret=secret,
            recv_window_ms=settings.bybit_recv_window_ms,
            http=http,
        )
        return cls(rest, order_prefix=settings.order_client_id_prefix)

    def close(self) -> None:
        self.rest.close()

    # --------------------------------------------------------------- orders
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
        # Only ever place orders under our own prefix (idempotency key = orderLinkId).
        assert_owned_client_order_id(client_order_id, self.order_prefix)
        body: dict[str, Any] = {
            "category": self.category,
            "symbol": symbol,
            "side": bybit_side(side),
            "orderType": order_type,
            "qty": str(qty),
            "orderLinkId": client_order_id,
            "reduceOnly": reduce_only,
        }
        if price is not None:
            body["price"] = str(price)
        if stop_loss is not None:
            body["stopLoss"] = str(stop_loss)
        if take_profit is not None:
            body["takeProfit"] = str(take_profit)
        if time_in_force is not None:
            body["timeInForce"] = time_in_force

        data = self.rest.signed_post("/v5/order/create", body)
        result = data.get("result") or {}
        return ExchangeOrder(
            client_order_id=str(result.get("orderLinkId") or client_order_id),
            exchange_order_id=str(result.get("orderId")) if result.get("orderId") else None,
            symbol=symbol,
            side=bybit_side(side),
            order_type=order_type,
            quantity=Decimal(str(qty)),
            filled_quantity=Decimal("0"),
            avg_price=None,
            status=ExecState.acknowledged,
            reduce_only=reduce_only,
            raw=data,
        )

    def cancel_order(self, *, symbol: str, client_order_id: str) -> dict[str, Any]:
        # Never cancel a foreign-prefix order.
        assert_owned_client_order_id(client_order_id, self.order_prefix)
        return self.rest.signed_post(
            "/v5/order/cancel",
            {"category": self.category, "symbol": symbol, "orderLinkId": client_order_id},
        )

    def get_open_orders(self, *, symbol: str | None = None) -> list[ExchangeOrder]:
        data = self.rest.signed_get(
            "/v5/order/realtime", {"category": self.category, "symbol": symbol}
        )
        return [map_order(row) for row in _rows(data)]

    def get_order(self, *, symbol: str, client_order_id: str) -> ExchangeOrder | None:
        data = self.rest.signed_get(
            "/v5/order/realtime",
            {"category": self.category, "symbol": symbol, "orderLinkId": client_order_id},
        )
        rows = _rows(data)
        return map_order(rows[0]) if rows else None

    def get_executions(self, *, symbol: str | None = None) -> list[ExchangeFill]:
        data = self.rest.signed_get(
            "/v5/execution/list", {"category": self.category, "symbol": symbol}
        )
        return [map_execution(row) for row in _rows(data)]

    def get_positions(self, *, symbol: str | None = None) -> list[ExchangePosition]:
        data = self.rest.signed_get(
            "/v5/position/list", {"category": self.category, "symbol": symbol}
        )
        return [map_position(row) for row in _rows(data)]

    def get_wallet_balance(self, *, account_type: str = "UNIFIED") -> dict[str, Any]:
        return self.rest.signed_get("/v5/account/wallet-balance", {"accountType": account_type})
