"""Bybit private WS: auth signature, subscribe/parse, dispatch, reconnect — all network-free."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from crypto_trading_bot.exchange.bybit.private_websocket import (
    BybitPrivateWebSocket,
    auth_message,
    parse_private_message,
)
from crypto_trading_bot.exchange.bybit.signing import sign_ws_auth

_KEY = "demo-key"
_SECRET = "demo-secret"


def test_sign_ws_auth_is_deterministic_hmac() -> None:
    sig = sign_ws_auth(api_secret=_SECRET, expires=1700000000000)
    assert sig == sign_ws_auth(api_secret=_SECRET, expires=1700000000000)
    assert sig != sign_ws_auth(api_secret=_SECRET, expires=1700000000001)
    assert len(sig) == 64  # hex sha256


def test_auth_message_shape() -> None:
    msg = json.loads(auth_message(_KEY, _SECRET, expires_ms=1700000000000))
    assert msg["op"] == "auth"
    assert msg["args"][0] == _KEY and msg["args"][1] == 1700000000000
    assert msg["args"][2] == sign_ws_auth(api_secret=_SECRET, expires=1700000000000)


def _order_frame() -> str:
    return json.dumps({"topic": "order", "data": [{
        "symbol": "ETHUSDT", "orderId": "oid1", "orderLinkId": "CBOT_OPUS-1", "side": "Buy",
        "orderType": "Market", "qty": "0.1", "cumExecQty": "0.1", "avgPrice": "3000",
        "orderStatus": "Filled", "reduceOnly": False}]})


def _exec_frame() -> str:
    return json.dumps({"topic": "execution", "data": [{
        "symbol": "ETHUSDT", "orderId": "oid1", "orderLinkId": "CBOT_OPUS-1", "execId": "e1",
        "side": "Buy", "execPrice": "3000", "execQty": "0.1", "execFee": "0.01"}]})


def _position_frame() -> str:
    return json.dumps({"topic": "position", "data": [{
        "symbol": "ETHUSDT", "side": "Buy", "size": "0.1", "avgPrice": "3000",
        "unrealisedPnl": "0"}]})


def test_parse_dispatches_each_private_topic() -> None:
    t, orders = parse_private_message(_order_frame())
    assert t == "order" and orders[0].client_order_id == "CBOT_OPUS-1"
    assert orders[0].filled_quantity == Decimal("0.1")

    t, fills = parse_private_message(_exec_frame())
    assert t == "execution" and fills[0].exec_id == "e1" and fills[0].price == Decimal("3000")

    t, pos = parse_private_message(_position_frame())
    assert t == "position" and pos[0].symbol == "ETHUSDT" and pos[0].size == Decimal("0.1")


def test_parse_ignores_acks_and_noise() -> None:
    assert parse_private_message(json.dumps({"op": "auth", "success": True})) == (None, [])
    assert parse_private_message(json.dumps({"success": True, "op": "subscribe"})) == (None, [])
    assert parse_private_message(json.dumps({"op": "pong"})) == (None, [])
    assert parse_private_message("not json") == (None, [])


def test_requires_key_and_secret() -> None:
    with pytest.raises(ValueError, match="API key and secret"):
        BybitPrivateWebSocket("", _SECRET)


class _FakeTransport:
    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)
        self.sent: list[str] = []

    def send(self, message: str) -> None:
        self.sent.append(message)

    def recv(self) -> str:
        return self.messages.pop(0) if self.messages else ""

    def close(self) -> None: ...


def test_run_authenticates_subscribes_and_dispatches() -> None:
    fake = _FakeTransport([
        json.dumps({"op": "auth", "success": True}),
        json.dumps({"op": "subscribe", "success": True}),
        _order_frame(),
        _exec_frame(),
    ])
    ws = BybitPrivateWebSocket(
        _KEY, _SECRET, transport_factory=lambda url: fake, ping_interval=999
    )
    orders: list = []
    fills: list = []
    ws.run(
        on_order=orders.append,
        on_execution=fills.append,
        stop=lambda: len(orders) >= 1 and len(fills) >= 1,
        sleep=lambda s: None,
    )
    assert len(orders) == 1 and len(fills) == 1
    # First two frames sent are auth then subscribe.
    assert json.loads(fake.sent[0])["op"] == "auth"
    sub = json.loads(fake.sent[1])
    assert sub["op"] == "subscribe" and "order" in sub["args"] and "execution" in sub["args"]


def test_run_reconnects_and_reauths_after_error() -> None:
    class _Dropping:
        def send(self, m: str) -> None: ...
        def recv(self) -> str:
            raise ConnectionError("dropped")
        def close(self) -> None: ...

    good = _FakeTransport([_order_frame()])
    transports = [_Dropping(), good]
    ws = BybitPrivateWebSocket(
        _KEY, _SECRET, transport_factory=lambda url: transports.pop(0), ping_interval=999
    )
    orders: list = []
    ws.run(on_order=orders.append, stop=lambda: len(orders) >= 1, sleep=lambda s: None)
    assert len(orders) == 1 and transports == []  # recovered + re-authed on the 2nd connection
    assert json.loads(good.sent[0])["op"] == "auth"  # re-authenticated after reconnect
