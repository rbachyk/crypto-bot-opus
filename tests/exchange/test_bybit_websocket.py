"""Bybit public WS: kline parsing, subscribe/stream loop, reconnect — all network-free."""

from __future__ import annotations

import json
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Timeframe
from crypto_trading_bot.exchange.bybit.websocket import (
    BybitPublicWebSocket,
    kline_topic,
    parse_kline_message,
    subscribe_message,
)

_TOPIC = kline_topic("ETHUSDT", Timeframe.m1)
_MAP = {_TOPIC: ("ETHUSDT", Timeframe.m1)}


def _kline_frame(*, confirm: bool, close: str = "3010") -> str:
    return json.dumps(
        {
            "topic": _TOPIC,
            "type": "snapshot",
            "data": [
                {
                    "start": 1_700_000_000_000,
                    "interval": "1",
                    "open": "3000",
                    "high": "3015",
                    "low": "2995",
                    "close": close,
                    "volume": "12.5",
                    "turnover": "37500",
                    "confirm": confirm,
                }
            ],
        }
    )


def test_kline_topic_and_subscribe_message() -> None:
    assert _TOPIC == "kline.1.ETHUSDT"
    msg = json.loads(subscribe_message([_TOPIC]))
    assert msg == {"op": "subscribe", "args": ["kline.1.ETHUSDT"]}


def test_parse_returns_confirmed_kline_only() -> None:
    klines = parse_kline_message(_kline_frame(confirm=True), _MAP, category="linear")
    assert len(klines) == 1
    k = klines[0]
    assert k.symbol == "ETHUSDT" and k.timeframe is Timeframe.m1
    assert k.open == Decimal("3000") and k.close == Decimal("3010")
    assert k.source["stream"] == "ws"


def test_parse_ignores_unconfirmed_and_noise() -> None:
    assert parse_kline_message(_kline_frame(confirm=False), _MAP) == []  # still-forming bar
    assert parse_kline_message(json.dumps({"op": "pong"}), _MAP) == []  # heartbeat ack
    assert parse_kline_message(json.dumps({"success": True}), _MAP) == []  # subscribe ack
    assert parse_kline_message("not json", _MAP) == []
    assert parse_kline_message(json.dumps({"topic": "tickers.ETHUSDT"}), _MAP) == []


class _FakeTransport:
    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)
        self.sent: list[str] = []
        self.closed = False

    def send(self, message: str) -> None:
        self.sent.append(message)

    def recv(self) -> str:
        return self.messages.pop(0) if self.messages else ""

    def close(self) -> None:
        self.closed = True


def test_stream_subscribes_and_delivers_confirmed_klines() -> None:
    fake = _FakeTransport([json.dumps({"success": True}), _kline_frame(confirm=True)])
    ws = BybitPublicWebSocket(transport_factory=lambda url: fake, ping_interval=999)
    got: list = []
    ws.run(
        [("ETHUSDT", Timeframe.m1)],
        got.append,
        stop=lambda: len(got) >= 1,
        sleep=lambda s: None,
    )
    assert len(got) == 1 and got[0].close == Decimal("3010")
    # It sent a subscribe with our topic, and closed the transport on exit.
    sub = json.loads(fake.sent[0])
    assert sub["op"] == "subscribe" and "kline.1.ETHUSDT" in sub["args"]
    assert fake.closed is True


def test_stream_reconnects_after_a_transport_error() -> None:
    class _Dropping:
        def send(self, m: str) -> None: ...
        def recv(self) -> str:
            raise ConnectionError("dropped")
        def close(self) -> None: ...

    good = _FakeTransport([_kline_frame(confirm=True)])
    transports = [_Dropping(), good]
    ws = BybitPublicWebSocket(
        transport_factory=lambda url: transports.pop(0), ping_interval=999
    )
    got: list = []
    ws.run(
        [("ETHUSDT", Timeframe.m1)],
        got.append,
        stop=lambda: len(got) >= 1,
        sleep=lambda s: None,
    )
    assert len(got) == 1  # recovered on the second connection
    assert transports == []  # both transports were used
