"""Bybit v5 **private** WebSocket — real-time order / execution / position / wallet updates.

Authenticated stream of the account's own activity, so the bot learns the instant an order fills
or a position changes (essential for demo/live execution + reconciliation) instead of polling
REST. Reuses the REST mappers (``map_order`` / ``map_execution`` / ``map_position``) — the WS row
shape matches — and the same injectable ``WSTransport`` as the public client, so auth/subscribe/
parse/reconnect logic is fully testable without a socket or real keys.

Demo by default (``wss://stream-demo.bybit.com``); the real adapter is lazy-imported. The secret
is used only to sign the auth frame and is never logged.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Iterable
from typing import Any

from crypto_trading_bot.exchange.bybit.mapper import (
    ExchangeFill,
    ExchangeOrder,
    ExchangePosition,
    map_execution,
    map_order,
    map_position,
)
from crypto_trading_bot.exchange.bybit.signing import sign_ws_auth
from crypto_trading_bot.exchange.bybit.websocket import (
    TransportFactory,
    _websocket_client_factory,
)
from crypto_trading_bot.logging_config import get_logger

_log = get_logger("exchange.bybit.private_websocket")

# Private stream endpoints (authenticated). Demo trading uses the stream-demo host.
PRIVATE_WS_URLS = {
    "demo": "wss://stream-demo.bybit.com/v5/private",
    "mainnet": "wss://stream.bybit.com/v5/private",
}
PRIVATE_TOPICS = ("order", "execution", "position", "wallet")

OrderCallback = Callable[[ExchangeOrder], None]
FillCallback = Callable[[ExchangeFill], None]
PositionCallback = Callable[[ExchangePosition], None]
WalletCallback = Callable[[dict[str, Any]], None]


# --------------------------------------------------------------- pure helpers
def auth_message(api_key: str, api_secret: str, *, expires_ms: int) -> str:
    """Bybit private-WS auth frame: ``{"op":"auth","args":[key, expires, signature]}``."""
    signature = sign_ws_auth(api_secret=api_secret, expires=expires_ms)
    return json.dumps({"op": "auth", "args": [api_key, expires_ms, signature]})


def private_subscribe_message(topics: Iterable[str]) -> str:
    return json.dumps({"op": "subscribe", "args": list(topics)})


def parse_private_message(raw: str) -> tuple[str | None, list[Any]]:
    """Map a private frame to ``(topic, items)``; items are mapped domain objects ([] for noise)."""
    try:
        msg: Any = json.loads(raw)
    except (ValueError, TypeError):
        return None, []
    if not isinstance(msg, dict):
        return None, []
    topic = msg.get("topic")
    rows = msg.get("data") or []
    if topic == "order":
        return "order", [map_order(r) for r in rows if isinstance(r, dict)]
    if topic == "execution":
        return "execution", [map_execution(r) for r in rows if isinstance(r, dict)]
    if topic == "position":
        return "position", [map_position(r) for r in rows if isinstance(r, dict)]
    if topic == "wallet":
        return "wallet", [r for r in rows if isinstance(r, dict)]
    return None, []  # auth/subscribe acks, pongs, unknown topics


class BybitPrivateWebSocket:
    """Stream the account's own order/execution/position/wallet updates (authenticated)."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        env: str = "demo",
        url: str | None = None,
        transport_factory: TransportFactory | None = None,
        ping_interval: float = 20.0,
        recv_window_ms: int = 5_000,
        reconnect_backoff: float = 2.0,
        max_backoff: float = 30.0,
    ) -> None:
        if not api_key or not api_secret:
            raise ValueError("private websocket requires API key and secret")
        self.api_key = api_key
        self._api_secret = api_secret
        self.env = env
        self.url = url or PRIVATE_WS_URLS[env]
        self._factory = transport_factory or _websocket_client_factory()
        self.ping_interval = ping_interval
        self.recv_window_ms = recv_window_ms
        self.reconnect_backoff = reconnect_backoff
        self.max_backoff = max_backoff

    def _auth_frame(self, now_ms: int | None = None) -> str:
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        return auth_message(self.api_key, self._api_secret, expires_ms=now + self.recv_window_ms)

    def run(
        self,
        *,
        on_order: OrderCallback | None = None,
        on_execution: FillCallback | None = None,
        on_position: PositionCallback | None = None,
        on_wallet: WalletCallback | None = None,
        topics: Iterable[str] = PRIVATE_TOPICS,
        stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Auth, subscribe, dispatch private updates until ``stop()``; reconnects and re-auths."""
        should_stop = stop or (lambda: False)
        topic_list = list(topics)
        backoff = self.reconnect_backoff

        while not should_stop():
            try:
                transport = self._factory(self.url)
            except Exception as exc:  # any connect failure: backoff + retry
                _log.warning("private_ws_connect_failed", url=self.url, error=str(exc))
                sleep(min(backoff, self.max_backoff))
                backoff = min(backoff * 2, self.max_backoff)
                continue
            backoff = self.reconnect_backoff
            try:
                transport.send(self._auth_frame())
                transport.send(private_subscribe_message(topic_list))
                last_ping = time.monotonic()
                while not should_stop():
                    if time.monotonic() - last_ping >= self.ping_interval:
                        transport.send(json.dumps({"op": "ping"}))
                        last_ping = time.monotonic()
                    raw = transport.recv()
                    if not raw:
                        continue
                    topic, items = parse_private_message(raw)
                    for item in items:
                        if topic == "order" and on_order:
                            on_order(item)
                        elif topic == "execution" and on_execution:
                            on_execution(item)
                        elif topic == "position" and on_position:
                            on_position(item)
                        elif topic == "wallet" and on_wallet:
                            on_wallet(item)
            except Exception as exc:  # stream error: reconnect and re-auth
                _log.warning("private_ws_stream_error", error=str(exc))
                sleep(min(backoff, self.max_backoff))
            finally:
                with contextlib.suppress(Exception):
                    transport.close()
