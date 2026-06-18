"""Deterministic market-data replay.

Replay produces the *same* ordered sequence every time for a given symbol /
timeframe / window, which is the foundation for reproducible backtesting in later
phases. Ordering is by ``open_time`` ascending; de-duplication keeps one candle
per timestamp.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime

from crypto_trading_bot.data.quality import dedupe_klines
from crypto_trading_bot.data.repository import MarketKlineRepository, kline_to_domain
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe


def deterministic_sequence(klines: Iterable[Kline]) -> list[Kline]:
    """Return a deterministic, de-duplicated, ascending sequence of klines.

    The output depends only on the *set* of klines, not their input order.
    """
    return dedupe_klines(klines)


class MarketDataReplayer:
    """Replays stored klines from the persistence layer deterministically."""

    def __init__(self, repository: MarketKlineRepository) -> None:
        self.repository = repository

    def stream(
        self,
        exchange: Exchange | str,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Iterator[Kline]:
        """Yield domain klines in deterministic ascending ``open_time`` order."""
        rows = self.repository.get_range(exchange, symbol, timeframe, start=start, end=end)
        for row in rows:
            yield kline_to_domain(row)

    def sequence(
        self,
        exchange: Exchange | str,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Kline]:
        return list(self.stream(exchange, symbol, timeframe, start=start, end=end))
