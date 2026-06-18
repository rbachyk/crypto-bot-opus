"""Market-data services (Phase 3): storage, quality checks, replay, downloader.

Public market data only — no private API, no orders, no trading decisions.
"""

from __future__ import annotations

from crypto_trading_bot.data.downloader import DownloadResult, HistoricalKlineDownloader
from crypto_trading_bot.data.quality import (
    Gap,
    QualityReport,
    assess_quality,
    dedupe_klines,
    find_duplicate_open_times,
    find_gaps,
    is_stale,
    klines_are_stale,
)
from crypto_trading_bot.data.replay import MarketDataReplayer, deterministic_sequence
from crypto_trading_bot.data.repository import (
    MarketKlineRepository,
    UpsertResult,
    kline_to_domain,
)

__all__ = [
    "DownloadResult",
    "Gap",
    "HistoricalKlineDownloader",
    "MarketDataReplayer",
    "MarketKlineRepository",
    "QualityReport",
    "UpsertResult",
    "assess_quality",
    "dedupe_klines",
    "deterministic_sequence",
    "find_duplicate_open_times",
    "find_gaps",
    "is_stale",
    "kline_to_domain",
    "klines_are_stale",
]
