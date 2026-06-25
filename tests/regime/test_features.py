"""Feature unit tests - swing pivots (the building block for §13.1 structure entries)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime import features as feat

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _bar(i: int, c: float) -> Kline:
    t = _T0 + timedelta(minutes=5 * i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m5,
        open_time=t, close_time=t + timedelta(minutes=5),
        open=Decimal(str(c)), high=Decimal(str(c + 0.2)), low=Decimal(str(c - 0.2)),
        close=Decimal(str(c)), volume=Decimal("1"),
    )


def _ramp(targets_and_lengths: list[tuple[float, int]]) -> list[Kline]:
    closes = [targets_and_lengths[0][0]]
    for target, n in targets_and_lengths[1:]:
        start = closes[-1]
        for k in range(1, n + 1):
            closes.append(start + (target - start) * k / n)
    return [_bar(i, c) for i, c in enumerate(closes)]


def test_swing_pivots_finds_alternating_highs_and_lows() -> None:
    # A clean zig-zag (doji bars): up to 110, down to 102, up to 117 -> a pivot high, a pivot low,
    # a pivot high, in order. The last leg's extreme stays unconfirmed (no `right` bars after it).
    candles = _ramp([(100, 1), (110, 6), (102, 6), (117, 6)])
    highs, lows = feat.swing_pivots(candles, left=3, right=3)
    assert [round(p, 1) for _, p in highs] == [110.2]  # only the confirmed first peak
    assert [round(p, 1) for _, p in lows] == [101.8]
    # highs/lows are strictly ordered by index (a real sequence, not a tally).
    assert all(highs[i][0] < highs[i + 1][0] for i in range(len(highs) - 1))


def test_swing_pivots_no_lookahead_last_bars_never_pivot() -> None:
    candles = _ramp([(100, 1), (120, 30)])  # monotonic up: no interior fractal pivots at all
    highs, lows = feat.swing_pivots(candles, left=3, right=3)
    # a pivot needs `right` bars after it, so nothing in the final `right` bars can be a pivot
    assert all(idx <= len(candles) - 1 - 3 for idx, _ in highs + lows)
