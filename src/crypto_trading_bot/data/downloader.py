"""Historical kline downloader.

Pulls public klines from a :class:`PublicMarketDataClient`, paginating forward in
time, and stores them via :class:`MarketKlineRepository` with deterministic
de-duplication. No credentials, no orders, no trading decisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from crypto_trading_bot.data.repository import MarketKlineRepository, UpsertResult
from crypto_trading_bot.domain.market_data import Timeframe, utc_from_millis
from crypto_trading_bot.exchange.base import PublicMarketDataClient


@dataclass(frozen=True)
class DownloadResult:
    symbol: str
    timeframe: str
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    pages: int = 0

    @property
    def stored(self) -> int:
        return self.inserted + self.updated


class HistoricalKlineDownloader:
    """Downloads and stores historical klines for one symbol/timeframe."""

    def __init__(
        self,
        client: PublicMarketDataClient,
        repository: MarketKlineRepository,
        *,
        bot_instance_id: str,
    ) -> None:
        self.client = client
        self.repository = repository
        self.bot_instance_id = bot_instance_id

    def download(
        self,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime,
        end: datetime,
        page_limit: int = 1000,
        max_pages: int = 1000,
    ) -> DownloadResult:
        tf = (
            timeframe if isinstance(timeframe, Timeframe) else Timeframe.from_string(str(timeframe))
        )
        step_ms = tf.milliseconds

        cursor = start
        fetched = pages = 0
        totals = UpsertResult()
        last_open_time: datetime | None = None

        for _ in range(max_pages):
            # Bybit's kline endpoint is end-anchored: passing `end` returns the NEWEST page ending
            # at `end`, so paging forward with both bounds only ever yields the final page. We pass
            # `start` only (oldest page from the cursor, ascending) and enforce `end` client-side.
            batch = self.client.fetch_klines(symbol, tf, start=cursor, end=None, limit=page_limit)
            batch = [k for k in batch if k.open_time <= end]
            # Drop anything we have already advanced past to avoid loops on a
            # provider that returns an inclusive boundary candle.
            if last_open_time is not None:
                batch = [k for k in batch if k.open_time > last_open_time]
            if not batch:
                break

            pages += 1
            fetched += len(batch)
            result = self.repository.upsert_many(batch, bot_instance_id=self.bot_instance_id)
            totals = UpsertResult(
                inserted=totals.inserted + result.inserted,
                updated=totals.updated + result.updated,
            )

            last_open_time = batch[-1].open_time
            next_start = utc_from_millis(int(last_open_time.timestamp() * 1000) + step_ms)
            if next_start > end:
                break
            cursor = next_start

        return DownloadResult(
            symbol=symbol,
            timeframe=str(tf),
            fetched=fetched,
            inserted=totals.inserted,
            updated=totals.updated,
            pages=pages,
        )
