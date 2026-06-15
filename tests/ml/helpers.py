"""Shared candle builders + a one-shot strategy for ML dataset tests."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy

MIN = 60_000
D = Decimal


def kline(i: int, o: float, h: float, low: float, c: float, v: str = "10") -> Kline:
    return Kline(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        timeframe=Timeframe.m1,
        open_time=utc_from_millis(i * MIN),
        close_time=utc_from_millis(i * MIN + MIN),
        open=D(str(o)),
        high=D(str(h)),
        low=D(str(low)),
        close=D(str(c)),
        volume=D(v),
    )


def trend_candles(cycles: int = 8) -> list[Kline]:
    """Repeated trend-continuation setups (regime trend_up) so candidates accumulate."""
    rows: list[Kline] = []
    t = 0
    price = 100.0
    for _ in range(cycles):
        prev = price
        for i in range(30):
            c = price + i * 0.6
            rows.append(kline(t, prev, max(prev, c) + 0.3, min(prev, c) - 0.3, c))
            prev = c
            t += 1
        top = prev
        for c in (top - 0.4, top - 0.7, top - 0.85, top - 0.95, top - 1.0):
            rows.append(kline(t, prev, max(prev, c) + 0.15, min(prev, c) - 0.15, c))
            prev = c
            t += 1
        cc = top + 0.2
        rows.append(kline(t, prev, cc + 0.15, prev - 0.05, cc))
        prev = cc
        t += 1
        for _i in range(8):
            rows.append(kline(t, prev, prev + 0.3, prev - 0.3, prev))
            t += 1
        price = prev
    return rows


class OneShotLong(Strategy):
    """Fires one long entry when history reaches ``fire_len`` bars, else FLAT."""

    name = "oneshot_long"

    def __init__(self, fire_len: int, *, stop: str, target: str) -> None:
        self.fire_len = fire_len
        self._stop = Decimal(stop)
        self._target = Decimal(target)

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if len(history) == self.fire_len:
            return Signal(SignalType.long, self._stop, self._target, "oneshot")
        return FLAT
