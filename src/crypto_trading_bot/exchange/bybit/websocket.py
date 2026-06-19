"""Bybit v5 **public** WebSocket — real-time klines (no API key, no orders).

Streams confirmed OHLCV candles for a set of (symbol, timeframe) subscriptions and hands each
normalized :class:`Kline` to a callback. The networking is behind an injectable ``WSTransport``
so the parsing/subscribe/heartbeat/reconnect logic is fully testable without a socket — the real
adapter (``websocket-client``) is imported lazily only when actually connecting.

Public market data only: this never authenticates and never places orders.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from crypto_trading_bot.domain.market_data import (
    Exchange,
    Kline,
    Timeframe,
    utc_from_millis,
)
from crypto_trading_bot.logging_config import get_logger

_log = get_logger("exchange.bybit.websocket")

# Public stream endpoints by product category (no auth).
PUBLIC_WS_URLS = {
    "linear": "wss://stream.bybit.com/v5/public/linear",
    "spot": "wss://stream.bybit.com/v5/public/spot",
    "inverse": "wss://stream.bybit.com/v5/public/inverse",
}

KlineCallback = Callable[[Kline], None]


class WSTransport(Protocol):
    """Minimal synchronous WebSocket transport (so tests can inject a fake)."""

    def send(self, message: str) -> None: ...
    def recv(self) -> str: ...
    def close(self) -> None: ...


TransportFactory = Callable[[str], WSTransport]


# --------------------------------------------------------------- pure helpers
def kline_topic(symbol: str, timeframe: Timeframe) -> str:
    """Bybit kline topic, e.g. ``kline.1.ETHUSDT`` / ``kline.60.ETHUSDT``."""
    return f"kline.{timeframe.bybit_interval}.{symbol}"


def subscribe_message(topics: Iterable[str]) -> str:
    return json.dumps({"op": "subscribe", "args": list(topics)})


def parse_kline_message(
    raw: str, topic_map: dict[str, tuple[str, Timeframe]], *, category: str | None = None
) -> list[Kline]:
    """Parse a WS frame into **confirmed** klines (ignores partial candles, pings, acks).

    Only candles with ``confirm: true`` (the bar has closed) are returned, so a persisted kline is
    final — never a still-forming bar that would be rewritten next tick.
    """
    try:
        msg: Any = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(msg, dict):
        return []
    topic = msg.get("topic")
    if not isinstance(topic, str) or topic not in topic_map or not str(topic).startswith("kline."):
        return []
    symbol, timeframe = topic_map[topic]
    out: list[Kline] = []
    for row in msg.get("data") or []:
        if not isinstance(row, dict) or not row.get("confirm"):
            continue
        start_ms = int(row["start"])
        out.append(
            Kline(
                exchange=Exchange.bybit,
                symbol=symbol,
                timeframe=timeframe,
                open_time=utc_from_millis(start_ms),
                close_time=utc_from_millis(start_ms + timeframe.milliseconds),
                open=_dec(row["open"]),
                high=_dec(row["high"]),
                low=_dec(row["low"]),
                close=_dec(row["close"]),
                volume=_dec(row["volume"]),
                turnover=_dec(row["turnover"]) if row.get("turnover") is not None else None,
                source={"provider": "bybit", "category": category, "stream": "ws"},
            )
        )
    return out


def _dec(value: Any) -> Any:
    from decimal import Decimal

    return Decimal(str(value))


def _websocket_client_factory(timeout: float = 30.0) -> TransportFactory:
    """Default transport: a thin sync adapter over ``websocket-client`` (lazy import)."""

    def factory(url: str) -> WSTransport:
        import websocket  # lazy — websocket-client, only needed to actually connect

        conn: WSTransport = websocket.create_connection(url, timeout=timeout)
        return conn  # create_connection returns an object with send/recv/close

    return factory


@dataclass
class _Sub:
    symbol: str
    timeframe: Timeframe


class BybitPublicWebSocket:
    """Stream confirmed klines for a basket of (symbol, timeframe) subscriptions."""

    def __init__(
        self,
        *,
        category: str = "linear",
        url: str | None = None,
        transport_factory: TransportFactory | None = None,
        ping_interval: float = 20.0,
        reconnect_backoff: float = 2.0,
        max_backoff: float = 30.0,
    ) -> None:
        self.category = category
        self.url = url or PUBLIC_WS_URLS[category]
        self._factory = transport_factory or _websocket_client_factory()
        self.ping_interval = ping_interval
        self.reconnect_backoff = reconnect_backoff
        self.max_backoff = max_backoff

    def _topic_map(self, subs: Sequence[_Sub]) -> dict[str, tuple[str, Timeframe]]:
        return {kline_topic(s.symbol, s.timeframe): (s.symbol, s.timeframe) for s in subs}

    def run(
        self,
        subscriptions: Sequence[tuple[str, Timeframe]],
        on_kline: KlineCallback,
        *,
        stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Connect, subscribe, and deliver confirmed klines until ``stop()`` is true.

        Reconnects with capped exponential backoff on any transport error; sends a periodic ping
        so the server keeps the connection open. Deterministic to test: inject ``transport_factory``
        and ``stop``/``sleep``.
        """
        subs = [_Sub(sym, tf) for sym, tf in subscriptions]
        topic_map = self._topic_map(subs)
        should_stop = stop or (lambda: False)
        backoff = self.reconnect_backoff

        while not should_stop():
            try:
                transport = self._factory(self.url)
            except Exception as exc:
                _log.warning("ws_connect_failed", url=self.url, error=str(exc))
                sleep(min(backoff, self.max_backoff))
                backoff = min(backoff * 2, self.max_backoff)
                continue
            backoff = self.reconnect_backoff
            try:
                transport.send(subscribe_message(topic_map))
                last_ping = time.monotonic()
                while not should_stop():
                    now = time.monotonic()
                    if now - last_ping >= self.ping_interval:
                        transport.send(json.dumps({"op": "ping"}))
                        last_ping = now
                    raw = transport.recv()
                    if not raw:
                        continue
                    for kline in parse_kline_message(raw, topic_map, category=self.category):
                        on_kline(kline)
            except Exception as exc:
                _log.warning("ws_stream_error", error=str(exc))
                sleep(min(backoff, self.max_backoff))
            finally:
                with contextlib.suppress(Exception):
                    transport.close()
