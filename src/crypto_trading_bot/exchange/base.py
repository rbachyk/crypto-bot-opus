"""Abstract public market-data client.

Implementations fetch **public** data (klines now; ticker/funding/OI later) and
return normalized domain :class:`Kline` objects. They must never require API
credentials and must never place orders.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe


class PublicMarketDataClient(ABC):
    """Interface for read-only public market-data access."""

    exchange: Exchange

    @abstractmethod
    def fetch_klines(
        self,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 1000,
    ) -> list[Kline]:
        """Return klines for ``symbol``/``timeframe`` sorted by ``open_time`` ascending.

        Implementations validate the symbol and timeframe and raise
        :class:`~crypto_trading_bot.domain.market_data.InvalidSymbolError` /
        :class:`~crypto_trading_bot.domain.market_data.InvalidTimeframeError`
        respectively. No credentials are required.
        """
        raise NotImplementedError
