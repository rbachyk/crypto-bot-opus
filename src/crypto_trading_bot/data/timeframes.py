"""Multi-timeframe pipeline: resample 1m base candles into 5m / 15m / 1h / 4h streams (P1C).

Until now the runner fed the regime router the same single candle stream as both the 15m and the 1h
input - a proxy. This module builds the **true** higher-timeframe streams from 1m base candles so
the router, the alpha modules, and the cross-sectional ranks each see the timeframe they were
designed for (CLAUDE.md §6-§7).

Two correctness rules are non-negotiable:

* **closed candles only.** A higher-timeframe bucket is emitted only once its window has fully
  elapsed in the data (its close time is at or before the last 1m close). A partially-built bucket
  at the end of the data is never emitted - so the decision cycle can never see an incomplete 15m
  or 1h candle.
* **event-time access.** :meth:`SymbolTimeframes.closed_at_or_before` returns only the candles whose
  close time is ``<= t`` - so a 5m decision at ``t`` uses higher-timeframe candles that had already
  closed by ``t``, never a future or in-progress one.

Buckets are aligned to the epoch (e.g. 15m buckets at :00/:15/:30/:45). Gaps in the 1m data simply
produce missing higher-timeframe buckets rather than breaking the replay.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Kline, Timeframe, utc_from_millis

# Canonical P1C timeframes.
BASE_TIMEFRAME = Timeframe.m1
DECISION_TIMEFRAME = Timeframe.m5
REGIME_TIMEFRAME = Timeframe.m15
CONTEXT_TIMEFRAME = Timeframe.h1
RELATIVE_STRENGTH_TIMEFRAME = Timeframe.h1  # 4h is derived as a multiple of 1h (no 4h enum member)

# 4h is not a Timeframe enum member; we resample to it by an explicit millisecond bucket width.
_FOUR_HOUR_MS = 4 * 3_600_000

# Warmup minimums per timeframe (CLAUDE.md §4 P1C).
MIN_1M_BARS = 1440
MIN_5M_BARS = 288
MIN_15M_BARS = 80
MIN_1H_BARS = 80
MIN_4H_BARS = 30


def _epoch_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def resample(candles_1m: Sequence[Kline], *, bucket_ms: int) -> list[Kline]:
    """Resample 1m candles into ``bucket_ms``-wide candles. Emits **closed buckets only**.

    OHLCV rules: open=first open, high=max high, low=min low, close=last close, volume=sum,
    turnover=sum (when every constituent has it). A bucket whose close time is after the last 1m
    close is incomplete and is dropped. Gaps yield missing buckets, not errors.
    """
    if not candles_1m or bucket_ms <= 0:
        return []
    ordered = sorted(candles_1m, key=lambda k: k.open_time)
    data_end = ordered[-1].close_time
    symbol = ordered[0].symbol
    exchange = ordered[0].exchange

    buckets: dict[int, list[Kline]] = {}
    for k in ordered:
        idx = _epoch_ms(k.open_time) // bucket_ms
        buckets.setdefault(idx, []).append(k)

    out: list[Kline] = []
    for idx in sorted(buckets):
        start = utc_from_millis(idx * bucket_ms)
        end = utc_from_millis((idx + 1) * bucket_ms)
        if end > data_end:
            continue  # bucket window has not fully elapsed in the data -> not closed yet
        group = buckets[idx]
        turnovers = [k.turnover for k in group if k.turnover is not None]
        turnover = sum(turnovers, Decimal("0")) if len(turnovers) == len(group) else None
        out.append(
            Kline(
                exchange=exchange,
                symbol=symbol,
                timeframe=_timeframe_for(bucket_ms),
                open_time=start,
                close_time=end,
                open=group[0].open,
                high=max(k.high for k in group),
                low=min(k.low for k in group),
                close=group[-1].close,
                volume=sum((k.volume for k in group), Decimal("0")),
                turnover=turnover,
            )
        )
    return out


def _timeframe_for(bucket_ms: int) -> Timeframe:
    """Map a bucket width to a Timeframe enum member, or fall back to the largest known member."""
    for tf in Timeframe:
        if tf.milliseconds == bucket_ms:
            return tf
    # 4h has no enum member; tag it as 1h (closest supported label) - only the data matters here.
    return Timeframe.h1


@dataclass(frozen=True)
class SymbolTimeframes:
    """The resampled streams for one symbol, plus closed-event-time access."""

    symbol: str
    base_1m: list[Kline]
    decision_5m: list[Kline]
    regime_15m: list[Kline]
    context_1h: list[Kline]
    context_4h: list[Kline]

    @staticmethod
    def from_1m(candles_1m: Sequence[Kline]) -> SymbolTimeframes:
        ordered = sorted(candles_1m, key=lambda k: k.open_time)
        symbol = ordered[0].symbol if ordered else ""
        return SymbolTimeframes(
            symbol=symbol,
            base_1m=ordered,
            decision_5m=resample(ordered, bucket_ms=Timeframe.m5.milliseconds),
            regime_15m=resample(ordered, bucket_ms=Timeframe.m15.milliseconds),
            context_1h=resample(ordered, bucket_ms=Timeframe.h1.milliseconds),
            context_4h=resample(ordered, bucket_ms=_FOUR_HOUR_MS),
        )

    @staticmethod
    def closed_at_or_before(candles: Sequence[Kline], t: datetime) -> list[Kline]:
        """The candles whose close time is ``<= t`` (already closed by the decision time ``t``)."""
        closes = [k.close_time for k in candles]
        return list(candles[: bisect_right(closes, t)])

    def regime_15m_until(self, t: datetime) -> list[Kline]:
        return self.closed_at_or_before(self.regime_15m, t)

    def context_1h_until(self, t: datetime) -> list[Kline]:
        return self.closed_at_or_before(self.context_1h, t)

    def context_4h_until(self, t: datetime) -> list[Kline]:
        return self.closed_at_or_before(self.context_4h, t)

    def has_warmup(self, t: datetime) -> bool:
        """Whether every timeframe has enough closed history by ``t`` (CLAUDE.md §4 minimums)."""
        return (
            len([k for k in self.base_1m if k.close_time <= t]) >= MIN_1M_BARS
            and len(self.closed_at_or_before(self.decision_5m, t)) >= MIN_5M_BARS
            and len(self.regime_15m_until(t)) >= MIN_15M_BARS
            and len(self.context_1h_until(t)) >= MIN_1H_BARS
            and len(self.context_4h_until(t)) >= MIN_4H_BARS
        )


def build_timeframes(
    candles_1m_by_symbol: Mapping[str, Sequence[Kline]],
) -> dict[str, SymbolTimeframes]:
    """Build :class:`SymbolTimeframes` for every symbol from its 1m base candles."""
    return {
        symbol: SymbolTimeframes.from_1m(candles)
        for symbol, candles in candles_1m_by_symbol.items()
        if candles
    }


def missing_bucket_count(candles: Sequence[Kline], *, bucket_ms: int) -> int:
    """How many closed buckets are missing between the first and last candle (gap detection)."""
    if len(candles) < 2:
        return 0
    first = _epoch_ms(candles[0].open_time) // bucket_ms
    last = _epoch_ms(candles[-1].open_time) // bucket_ms
    expected = last - first + 1
    return max(0, expected - len(candles))
