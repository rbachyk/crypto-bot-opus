"""Historical downloader: pagination, storage, and deterministic dedupe."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from crypto_trading_bot.data.downloader import HistoricalKlineDownloader
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.domain.market_data import (
    Exchange,
    Kline,
    Timeframe,
    validate_symbol,
)
from crypto_trading_bot.exchange.base import PublicMarketDataClient
from tests.conftest import make_kline

INSTANCE = "opus"
MIN = 60_000


class FakeClient(PublicMarketDataClient):
    """Offline client that paginates a fixed in-memory series (no network)."""

    exchange = Exchange.bybit

    def __init__(self, series: list[Kline]) -> None:
        self.series = sorted(series, key=lambda k: k.open_time)
        self.calls = 0

    def fetch_klines(
        self,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 1000,
    ) -> list[Kline]:
        self.calls += 1
        validate_symbol(symbol)  # public-data validation, no credentials
        tf = (
            timeframe if isinstance(timeframe, Timeframe) else Timeframe.from_string(str(timeframe))
        )
        rows = [
            k
            for k in self.series
            if k.timeframe == tf
            and (start is None or k.open_time >= start)
            and (end is None or k.open_time <= end)
        ]
        return rows[:limit]


class EndAnchoredFakeClient(PublicMarketDataClient):
    """Mimics the REAL Bybit kline endpoint: with `end` set it returns the newest page ending at
    `end`; with `start` only it returns the oldest page from the cursor. A downloader that pages
    with `end` set would therefore only ever capture the final page."""

    exchange = Exchange.bybit

    def __init__(self, series: list[Kline]) -> None:
        self.series = sorted(series, key=lambda k: k.open_time)

    def fetch_klines(
        self,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 1000,
    ) -> list[Kline]:
        validate_symbol(symbol)
        if end is not None:  # end-anchored: newest `limit` bars ending at end
            window = [k for k in self.series if k.open_time <= end]
            return window[-limit:]
        window = [k for k in self.series if start is None or k.open_time >= start]
        return window[:limit]


def test_download_pages_full_range_against_end_anchored_provider(session: Session) -> None:
    # 5 bars, 2 per page -> only completes if the downloader pages with `start` (not `end`).
    series = [make_kline(open_ms=i * MIN) for i in range(5)]
    repo = MarketKlineRepository(session)
    downloader = HistoricalKlineDownloader(
        EndAnchoredFakeClient(series), repo, bot_instance_id=INSTANCE
    )
    result = downloader.download(
        "ETHUSDT", Timeframe.m1,
        start=series[0].open_time, end=series[-1].open_time, page_limit=2,
    )
    assert result.inserted == 5  # the whole range, not just the final page
    assert repo.count(Exchange.bybit, "ETHUSDT", Timeframe.m1) == 5


def test_download_stores_full_series(session: Session) -> None:
    series = [make_kline(open_ms=i * MIN) for i in range(5)]
    client = FakeClient(series)
    repo = MarketKlineRepository(session)
    downloader = HistoricalKlineDownloader(client, repo, bot_instance_id=INSTANCE)

    result = downloader.download(
        "ETHUSDT",
        Timeframe.m1,
        start=series[0].open_time,
        end=series[-1].open_time,
        page_limit=2,  # force multiple pages
    )

    assert result.inserted == 5
    assert result.updated == 0
    assert result.pages >= 2  # paginated
    assert repo.count(Exchange.bybit, "ETHUSDT", Timeframe.m1) == 5


def test_redownload_updates_without_duplicates(session: Session) -> None:
    series = [make_kline(open_ms=i * MIN) for i in range(4)]
    client = FakeClient(series)
    repo = MarketKlineRepository(session)
    downloader = HistoricalKlineDownloader(client, repo, bot_instance_id=INSTANCE)

    downloader.download(
        "ETHUSDT", Timeframe.m1, start=series[0].open_time, end=series[-1].open_time
    )
    second = downloader.download(
        "ETHUSDT", Timeframe.m1, start=series[0].open_time, end=series[-1].open_time
    )

    assert second.inserted == 0
    assert second.updated == 4
    assert repo.count(Exchange.bybit, "ETHUSDT", Timeframe.m1) == 4
