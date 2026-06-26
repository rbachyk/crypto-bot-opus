"""Deterministic regime features from closed candles (RegimeRouterV2 inputs, CLAUDE.md §10).

These are statistical descriptors of price behaviour - slope, efficiency, volatility, range
structure, wickiness - each reduced to a ``[0, 1]`` (or signed) value the router blends into regime
scores. Everything uses **past/current** candles only; nothing looks ahead. Computation is in
``float`` (these are not money values); the router converts the final scores to ``Decimal`` at the
boundary for the candidate components.
"""

from __future__ import annotations

from collections.abc import Sequence

from crypto_trading_bot.domain.market_data import Kline


def closes(candles: Sequence[Kline]) -> list[float]:
    return [float(c.close) for c in candles]


def ema(values: Sequence[float], period: int) -> float:
    """Exponential moving average of the last values (returns the final EMA)."""
    if not values:
        return 0.0
    k = 2.0 / (period + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def true_ranges(candles: Sequence[Kline]) -> list[float]:
    out: list[float] = []
    prev_close: float | None = None
    for c in candles:
        hi, lo, close = float(c.high), float(c.low), float(c.close)
        if prev_close is None:
            out.append(hi - lo)
        else:
            out.append(max(hi - lo, abs(hi - prev_close), abs(lo - prev_close)))
        prev_close = close
    return out


def atr(candles: Sequence[Kline], period: int) -> float:
    tr = true_ranges(candles)
    if not tr:
        return 0.0
    window = tr[-period:]
    return sum(window) / len(window)


def efficiency_ratio(candles: Sequence[Kline], period: int) -> float:
    """Kaufman efficiency ratio over the last ``period`` bars, in ``[0, 1]`` (1 = pure trend)."""
    cs = closes(candles)
    if len(cs) <= period:
        return 0.0
    window = cs[-(period + 1):]
    net = abs(window[-1] - window[0])
    path = sum(abs(window[i] - window[i - 1]) for i in range(1, len(window)))
    return 0.0 if path == 0 else max(0.0, min(1.0, net / path))


def net_move_atr(candles: Sequence[Kline], period: int) -> float:
    """Signed NET directional travel over the last ``period`` bars, in ATR units.

    ``(close[-1] - close[-period]) / ATR``. Unlike efficiency ratio (inherently low on crypto - a
    strong move pulls back, so ER ~0.45 even in a 7%/day trend) and unlike EMA-displacement (~0 in a
    steady trend, the EMA tracks price), the NET move is LARGE in any sustained directional move
    (~several ATR) and ~0 in a range. The robust trend-strength signal for crypto.
    """
    cs = closes(candles)
    a = atr(candles, period)
    if a <= 0 or len(cs) <= period:
        return 0.0
    return (cs[-1] - cs[-(period + 1)]) / a


def slope_norm(candles: Sequence[Kline], period: int) -> float:
    """EMA-based slope over ``period`` bars, normalised by ATR, squashed to roughly ``[-1, 1]``."""
    cs = closes(candles)
    if len(cs) <= period:
        return 0.0
    e_now = ema(cs[-period:], period)
    e_prev = ema(cs[-2 * period: -period] or cs[:1], period)
    a = atr(candles, period)
    if a <= 0:
        return 0.0
    raw = (e_now - e_prev) / (a * period)
    return max(-1.0, min(1.0, raw))


def ema_distance_atr(
    candles: Sequence[Kline], *, baseline_span: int, atr_period: int
) -> float:
    """Signed distance of the latest close from a slow EMA baseline, in ATR units (displacement).

    Positive = price above the slow EMA (up-trend), negative = below (down-trend); the magnitude
    grows with trend strength (empirically ~+/-5 ATR in strong trends, ~0 in ranges). This is a
    robust directional/strength signal, unlike a fast-EMA "above fraction" which inverts in trends.
    """
    cs = closes(candles)
    if len(cs) < baseline_span:
        return 0.0
    a = atr(candles, atr_period)
    if a <= 0:
        return 0.0
    baseline = ema(cs[-baseline_span:], baseline_span)
    return (cs[-1] - baseline) / a


def swing_structure(candles: Sequence[Kline], period: int) -> float:
    """Swing structure over the window, in ``[-1, 1]`` - a real higher-high/higher-low analysis.

    Compares the extremes of the recent third of the window to the earliest third (NOT a
    bar-direction tally): a higher-high (recent peak above the earlier peak) and a higher-low
    (recent trough above the earlier trough). Robust to pullbacks - a pull-back keeps a higher low
    above the early trend's trough even while the immediate bar is down.

    * ``+1`` = higher-high AND higher-low - a textbook uptrend structure;
    * ``-1`` = lower-high AND lower-low - a downtrend structure;
    * ``0``  = mixed (HH+LL = expansion, LH+HL = contraction/range).

    This is what trend continuation / pull-back entries actually need: confirmation that the larger
    swing structure is intact, independent of the immediate bar's direction.
    """
    window = list(candles)[-period:]
    third = len(window) // 3
    if third < 2:
        return 0.0
    early, recent = window[:third], window[-third:]
    early_hi = max(float(c.high) for c in early)
    early_lo = min(float(c.low) for c in early)
    recent_hi = max(float(c.high) for c in recent)
    recent_lo = min(float(c.low) for c in recent)
    higher_high = 1.0 if recent_hi > early_hi else -1.0
    higher_low = 1.0 if recent_lo > early_lo else -1.0
    return 0.5 * higher_high + 0.5 * higher_low


def swing_pivots(
    candles: Sequence[Kline], *, left: int, right: int
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Confirmed fractal swing pivots: ``(pivot_highs, pivot_lows)`` as ``(index, price)`` lists.

    A pivot high at ``i`` has its high strictly above the highs of the ``left`` bars before and the
    ``right`` bars after it; a pivot low mirrors that with lows. A pivot is only emitted once
    ``right`` bars have closed after it, so the most recent pivot is at least ``right`` bars old -
    **no lookahead**. Indices are positions within the passed ``candles`` sequence (callers pass a
    bounded recent window to keep this O(window), not O(history)).
    """
    n = len(candles)
    highs = [float(c.high) for c in candles]
    lows = [float(c.low) for c in candles]
    pivot_hi: list[tuple[int, float]] = []
    pivot_lo: list[tuple[int, float]] = []
    for i in range(left, n - right):
        h = highs[i]
        if all(h > highs[j] for j in range(i - left, i)) and all(
            h > highs[j] for j in range(i + 1, i + right + 1)
        ):
            pivot_hi.append((i, h))
        lo = lows[i]
        if all(lo < lows[j] for j in range(i - left, i)) and all(
            lo < lows[j] for j in range(i + 1, i + right + 1)
        ):
            pivot_lo.append((i, lo))
    return pivot_hi, pivot_lo


def structure_score(candles: Sequence[Kline], period: int) -> float:
    """Directional bar tendency over the window: (up-closes - down-closes) / total, in ``[-1, 1]``.

    Counts close-to-close up vs down moves (not swing highs/lows - see :func:`swing_structure` for a
    real HH/HL analysis): +1 = every bar closed up, -1 = every bar closed down, 0 = balanced.
    """
    cs = closes(candles)
    if len(cs) <= period:
        return 0.0
    window = cs[-(period + 1):]
    ups = sum(1 for i in range(1, len(window)) if window[i] > window[i - 1])
    downs = (len(window) - 1) - ups
    total = ups + downs
    return 0.0 if total == 0 else (ups - downs) / total


def wick_body_ratio(candles: Sequence[Kline], period: int) -> float:
    """Mean (upper+lower wick)/body over the last ``period`` bars (0 = marubozu, large = doji)."""
    window = candles[-period:]
    ratios: list[float] = []
    for c in window:
        hi, lo, op, close = float(c.high), float(c.low), float(c.open), float(c.close)
        body = abs(close - op)
        wick = (hi - lo) - body
        if hi - lo <= 0:
            continue
        ratios.append(wick / body if body > 0 else 5.0)
    return 0.0 if not ratios else sum(ratios) / len(ratios)


def donchian(candles: Sequence[Kline], period: int) -> tuple[float, float]:
    window = candles[-period:]
    return max(float(c.high) for c in window), min(float(c.low) for c in window)


def range_position(price: float, hi: float, lo: float) -> float:
    """Where ``price`` sits within ``[lo, hi]``, in ``[0, 1]`` (0.5 = mid)."""
    if hi <= lo:
        return 0.5
    return max(0.0, min(1.0, (price - lo) / (hi - lo)))


def close_location_value(candle: Kline) -> float:
    """Close position within the bar's range, in ``[0, 1]`` (1 = closed at the high)."""
    hi, lo, close = float(candle.high), float(candle.low), float(candle.close)
    if hi <= lo:
        return 0.5
    return max(0.0, min(1.0, (close - lo) / (hi - lo)))


def compression_percentile(candles: Sequence[Kline], period: int, lookback: int) -> float:
    """Current ``period``-bar range width vs its own ``lookback`` history, in ``[0, 1]``.

    Low = compressed (the current range is narrow relative to history) - the pre-breakout state.
    """
    if len(candles) < period + 2:
        return 0.5
    # Only the last (period + lookback) bars affect the result (recent width + lookback history), so
    # bound the scan: identical output, O(period*lookback) not O(len). Matters because this is
    # called every bar by the regime router and the (now range-eligible) compression module.
    needed = period + lookback + 1
    if len(candles) > needed:
        candles = candles[-needed:]
    widths: list[float] = []
    for end in range(period, len(candles) + 1):
        win = candles[end - period: end]
        widths.append(max(float(c.high) for c in win) - min(float(c.low) for c in win))
    if len(widths) < 2:
        return 0.5
    recent = widths[-1]
    hist = widths[-(lookback + 1): -1] or widths[:-1]
    below = sum(1 for w in hist if w < recent)
    return max(0.0, min(1.0, below / len(hist)))


def body_strength(candle: Kline) -> float:
    """Body as a fraction of the bar's range, in ``[0, 1]`` (1 = full-bodied)."""
    hi, lo = float(candle.high), float(candle.low)
    op, close = float(candle.open), float(candle.close)
    if hi <= lo:
        return 0.0
    return max(0.0, min(1.0, abs(close - op) / (hi - lo)))
