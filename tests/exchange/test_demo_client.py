"""Bybit demo execution client: signed requests, mapping, errors, ownership, guards."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.exchange.bybit.errors import (
    BybitAPIError,
    BybitAuthError,
    BybitTransportError,
)
from crypto_trading_bot.exchange.bybit.rest import BybitRestClient
from crypto_trading_bot.safety.ownership import OrderOwnershipError
from tests.conftest import make_settings, make_valid_mainnet_settings

D = Decimal
BASE = "https://api-demo.bybit.com"


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> BybitDemoExecutionClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    rest = BybitRestClient(
        base_url=BASE, api_key="KEY", api_secret="SEC", clock_ms=lambda: 1700000000000, http=http
    )
    return BybitDemoExecutionClient(rest, order_prefix="CBOT_OPUS")


def test_place_order_signs_request_and_maps_response() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = {k.lower(): v for k, v in request.headers.items()}
        seen["content"] = request.content.decode()
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={"retCode": 0, "result": {"orderId": "EX1", "orderLinkId": "CBOT_OPUS-1"}},
        )

    order = _client(handler).place_order(
        symbol="ETHUSDT", side="long", qty=D("0.01"), client_order_id="CBOT_OPUS-1"
    )
    assert order.exchange_order_id == "EX1"
    headers = seen["headers"]
    assert "x-bapi-sign" in headers  # type: ignore[operator]
    assert headers["x-bapi-api-key"] == "KEY"  # type: ignore[index]
    assert seen["path"] == "/v5/order/create"
    # Body carries the client-order-ID (idempotency key) and never the secret.
    assert "CBOT_OPUS-1" in seen["content"]  # type: ignore[operator]
    assert "SEC" not in seen["content"]  # type: ignore[operator]


def test_cancel_refuses_foreign_prefix_without_calling_exchange() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("must not contact exchange for a foreign order")

    client = _client(handler)
    for foreign in ("CBOT_CODEX-1", "CBOT_CLAUDE-1"):
        with pytest.raises(OrderOwnershipError):
            client.cancel_order(symbol="ETHUSDT", client_order_id=foreign)


def test_place_refuses_foreign_prefix() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("must not place a foreign order")

    with pytest.raises(OrderOwnershipError):
        _client(handler).place_order(
            symbol="ETHUSDT", side="long", qty=D("1"), client_order_id="CBOT_CODEX-1"
        )


def test_api_error_is_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"retCode": 110007, "retMsg": "insufficient balance"})

    with pytest.raises(BybitAPIError) as exc:
        _client(handler).place_order(
            symbol="ETHUSDT", side="long", qty=D("1"), client_order_id="CBOT_OPUS-1"
        )
    assert exc.value.ret_code == 110007


def test_transport_error_is_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(BybitTransportError):
        _client(handler).get_positions(symbol="ETHUSDT")


def test_get_open_orders_and_positions_map() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/order/realtime":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "result": {
                        "list": [{"orderLinkId": "CBOT_OPUS-1", "orderStatus": "New", "qty": "1"}]
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "retCode": 0,
                "result": {"list": [{"symbol": "ETHUSDT", "side": "Buy", "size": "0.2"}]},
            },
        )

    client = _client(handler)
    orders = client.get_open_orders(symbol="ETHUSDT")
    assert orders[0].client_order_id == "CBOT_OPUS-1"
    positions = client.get_positions(symbol="ETHUSDT")
    assert positions[0].is_open is True


# --- from_settings guards ----------------------------------------------------


def test_from_settings_refuses_mainnet_environment() -> None:
    settings = make_valid_mainnet_settings(bybit_demo_api_key="dk", bybit_demo_api_secret="ds")
    with pytest.raises(BybitAuthError):
        BybitDemoExecutionClient.from_settings(settings)


def test_from_settings_requires_demo_credentials() -> None:
    settings = make_settings()  # no demo creds
    with pytest.raises(ValueError, match="demo credentials"):
        BybitDemoExecutionClient.from_settings(settings)


def test_from_settings_builds_with_demo_creds() -> None:
    settings = make_settings(bybit_demo_api_key="dk", bybit_demo_api_secret="ds")
    http = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"retCode": 0}))
    )
    client = BybitDemoExecutionClient.from_settings(settings, http=http)
    assert client.rest.base_url == "https://api-demo.bybit.com"
    assert client.order_prefix == "CBOT_OPUS"
