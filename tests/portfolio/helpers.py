"""Shared builders for portfolio (multi-pair) tests."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis

MIN = 60_000
D = Decimal


def kline(i: int, o: float, h: float, low: float, c: float, symbol: str = "ETHUSDT") -> Kline:
    return Kline(
        exchange=Exchange.bybit,
        symbol=symbol,
        timeframe=Timeframe.m1,
        open_time=utc_from_millis(i * MIN),
        close_time=utc_from_millis(i * MIN + MIN),
        open=D(str(o)),
        high=D(str(h)),
        low=D(str(low)),
        close=D(str(c)),
        volume=D("10"),
    )


def long_continuation_series(symbol: str = "ETHUSDT") -> list[Kline]:
    """A trend-up leg → pullback → continuation bar (ends on the trigger bar).

    Mirrors the Phase 13 `RegimeTrendContinuationStrategy` valid-long fixture so a
    `PairAgent` produces an actual candidate at the final bar.
    """
    k: Callable[..., Kline] = lambda i, o, h, low, c: kline(i, o, h, low, c, symbol)  # noqa: E731
    cs: list[Kline] = []
    prev = 100.0
    for i in range(44):
        c = 100.0 + i * 0.6
        cs.append(k(i, prev, max(prev, c) + 0.3, min(prev, c) - 0.3, c))
        prev = c
    for c in (125.5, 125.2, 125.05, 124.95, 124.9):
        cs.append(k(len(cs), prev, max(prev, c) + 0.15, min(prev, c) - 0.15, c))
        prev = c
    cs.append(k(49, prev, 126.15, prev - 0.05, 126.0))  # continuation trigger
    return cs
