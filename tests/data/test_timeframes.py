"""Multi-timeframe resampling: correct OHLCV, closed-only buckets, and event-time access."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.data.timeframes import (
    SymbolTimeframes,
    missing_bucket_count,
    resample,
)
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _m1(i: int, o: float, h: float, low: float, c: float, *, vol: float = 1.0) -> Kline:
    t = _T0 + timedelta(minutes=i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m1,
        open_time=t, close_time=t + timedelta(minutes=1),
        open=D(str(o)), high=D(str(h)), low=D(str(low)), close=D(str(c)),
        volume=D(str(vol)), turnover=D("10"),
    )


def _ramp_1m(n: int) -> list[Kline]:
    return [_m1(i, 100 + i, 100 + i + 0.5, 100 + i - 0.5, 100 + i + 0.2, vol=1) for i in range(n)]


def test_resamples_1m_to_5m() -> None:
    five = resample(_ramp_1m(15), bucket_ms=Timeframe.m5.milliseconds)
    assert len(five) == 3
    b0 = five[0]
    assert b0.open == D("100")  # first open of minutes 0..4
    assert b0.high == D("104.5") and b0.low == D("99.5")  # max high / min low
    assert b0.close == D("104.2")  # last close (minute 4)
    assert b0.volume == D("5") and b0.turnover == D("50")  # sums
    assert b0.open_time == _T0 and b0.close_time == _T0 + timedelta(minutes=5)


def test_resamples_1m_to_15m() -> None:
    fifteen = resample(_ramp_1m(45), bucket_ms=Timeframe.m15.milliseconds)
    assert len(fifteen) == 3
    assert fifteen[0].close_time - fifteen[0].open_time == timedelta(minutes=15)


def test_resamples_1m_to_1h() -> None:
    hour = resample(_ramp_1m(180), bucket_ms=Timeframe.h1.milliseconds)
    assert len(hour) == 3
    assert hour[0].close_time - hour[0].open_time == timedelta(hours=1)


def test_resamples_1m_to_4h() -> None:
    four_h = resample(_ramp_1m(720), bucket_ms=4 * 3_600_000)
    assert len(four_h) == 3
    assert four_h[0].close_time - four_h[0].open_time == timedelta(hours=4)


def test_higher_timeframe_candle_only_available_after_close() -> None:
    # 17 one-minute candles -> only the three FULLY-closed 5m buckets; the partial 4th is dropped.
    five = resample(_ramp_1m(17), bucket_ms=Timeframe.m5.milliseconds)
    assert len(five) == 3
    assert five[-1].close_time <= _ramp_1m(17)[-1].close_time


def test_decision_cycle_excludes_incomplete_15m_candle() -> None:
    frames = SymbolTimeframes.from_1m(_ramp_1m(50))
    # At t between the 2nd and 3rd 15m close, only the candles closed by t are visible.
    t = _T0 + timedelta(minutes=32)  # 15m closes at :15, :30, :45 -> only :15 and :30 are <= t
    visible = frames.regime_15m_until(t)
    assert all(k.close_time <= t for k in visible)
    assert len(visible) == 2  # the :45 bucket (incomplete at t) is excluded


def test_decision_cycle_excludes_incomplete_1h_candle() -> None:
    frames = SymbolTimeframes.from_1m(_ramp_1m(200))
    t = _T0 + timedelta(minutes=125)  # 1h closes at :60, :120, :180 -> only :60, :120 are <= t
    visible = frames.context_1h_until(t)
    assert all(k.close_time <= t for k in visible)
    assert len(visible) == 2


def test_gaps_produce_missing_buckets_not_errors() -> None:
    # Drop minutes 5..9 (one whole 5m bucket missing).
    candles = [_m1(i, 100, 101, 99, 100) for i in range(20) if not (5 <= i < 10)]
    five = resample(candles, bucket_ms=Timeframe.m5.milliseconds)
    # Buckets at [0,5), [10,15), [15,20) are present; [5,10) is missing -> 1 gap.
    assert missing_bucket_count(five, bucket_ms=Timeframe.m5.milliseconds) == 1
