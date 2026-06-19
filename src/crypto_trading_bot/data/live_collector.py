"""Live market-data collector — persist confirmed klines streamed from the Bybit public WS.

Wires :class:`~crypto_trading_bot.exchange.bybit.websocket.BybitPublicWebSocket` to the
:class:`~crypto_trading_bot.data.repository.MarketKlineRepository`: every closed candle is upserted
by natural key (idempotent — a reconnect that replays a bar just updates it), and the latest open
time per series is tracked for the dashboard's freshness / stale-data check.

Public data only. No credentials, no orders.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Kline, Timeframe
from crypto_trading_bot.exchange.bybit.websocket import BybitPublicWebSocket
from crypto_trading_bot.logging_config import get_logger

_log = get_logger("data.live_collector")


class LiveDataCollector:
    """Persist confirmed klines from the public WS, tracking per-series freshness."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        websocket: BybitPublicWebSocket | None = None,
        category: str = "linear",
    ) -> None:
        self.database = database
        self.settings = settings
        self.instance = settings.bot_instance_id
        self.ws = websocket or BybitPublicWebSocket(category=category)
        # Latest confirmed open_time seen per (symbol, timeframe) — drives freshness reporting.
        self.last_seen: dict[tuple[str, str], datetime] = {}
        self.persisted = 0

    def on_kline(self, kline: Kline) -> None:
        """Upsert one confirmed candle (idempotent by natural key) and record its freshness."""
        with self.database.session() as session:
            _, created = MarketKlineRepository(session).upsert(
                kline, bot_instance_id=self.instance
            )
        self.last_seen[(kline.symbol, str(kline.timeframe))] = kline.open_time
        self.persisted += 1
        _log.info(
            "kline_persisted",
            symbol=kline.symbol,
            timeframe=str(kline.timeframe),
            open_time=kline.open_time.isoformat(),
            close=str(kline.close),
            created=created,
        )

    def run(
        self,
        subscriptions: Sequence[tuple[str, Timeframe]],
        *,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        """Stream + persist confirmed klines until ``stop()`` returns true (None = forever)."""
        _log.info(
            "live_collector_start",
            url=self.ws.url,
            subscriptions=[(s, str(t)) for s, t in subscriptions],
        )
        self.ws.run(subscriptions, self.on_kline, stop=stop)
