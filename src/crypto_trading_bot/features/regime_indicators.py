"""Alternative regime detectors driven by **non-MA indicators**.

The base :class:`~crypto_trading_bot.features.regime.RegimeDetector` decides trend from an SMA
fast/slow spread. These give genuinely different *second opinions* on the same regime labels, so a
strategy can be re-screened under different definitions of "what regime is this":

* :class:`AdxRegimeDetector` — **ADX / DMI** (Wilder directional movement). Trend strength from
  ADX, direction from +DI vs -DI (a momentum-of-direction measure, not a moving-average crossover).
* :class:`ChoppinessRegimeDetector` — **Choppiness Index + Donchian channel**. The Choppiness
  Index (ATR sum vs the N-bar range) says trending-vs-choppy; the Donchian channel position gives
  direction. No moving average involved.

Both are deterministic and no-look-ahead (only the passed window), produce the same
:class:`~crypto_trading_bot.domain.enums.MarketRegime` labels, and satisfy
:class:`~crypto_trading_bot.features.regime.RegimeDetectorProtocol`, so they drop into the
regime-routed strategy and the experiment gating unchanged.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeSnapshot


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _stdev(values: Sequence[float]) -> float:
    return statistics.pstdev(values) if len(values) >= 2 else 0.0


def _true_ranges(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    return [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(highs))
    ]


def _wilder_smooth(values: Sequence[float], period: int) -> list[float]:
    """Wilder's running smoothing: seed with the first ``period`` sum, then roll."""
    if len(values) < period:
        return []
    out = [sum(values[:period])]
    for v in values[period:]:
        out.append(out[-1] - out[-1] / period + v)
    return out


def adx_dmi(
    highs: list[float], lows: list[float], closes: list[float], *, period: int
) -> tuple[float, float, float]:
    """Return ``(adx, plus_di, minus_di)`` using Wilder's DMI/ADX. 0s if not enough bars."""
    n = len(highs)
    if n < 2 * period + 1:
        return 0.0, 0.0, 0.0
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
    tr = _true_ranges(highs, lows, closes)
    str_ = _wilder_smooth(tr, period)
    s_plus = _wilder_smooth(plus_dm, period)
    s_minus = _wilder_smooth(minus_dm, period)
    dx: list[float] = []
    for tr_s, p_s, m_s in zip(str_, s_plus, s_minus, strict=True):
        if tr_s <= 0:
            dx.append(0.0)
            continue
        pdi = 100.0 * p_s / tr_s
        mdi = 100.0 * m_s / tr_s
        denom = pdi + mdi
        dx.append(100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0)
    if not dx:
        return 0.0, 0.0, 0.0
    adx = _mean(dx[-period:])
    last_tr = str_[-1] if str_ else 0.0
    plus_di = 100.0 * s_plus[-1] / last_tr if last_tr > 0 else 0.0
    minus_di = 100.0 * s_minus[-1] / last_tr if last_tr > 0 else 0.0
    return adx, plus_di, minus_di


def choppiness_index(
    highs: list[float], lows: list[float], closes: list[float], *, window: int
) -> float:
    """Choppiness Index over ``window`` bars: ~100 = choppy/range, ~0 = strong trend."""
    tr = _true_ranges(highs, lows, closes)
    if len(tr) < window or window < 2:
        return 50.0
    atr_sum = sum(tr[-window:])
    hi = max(highs[-window:])
    lo = min(lows[-window:])
    rng = hi - lo
    if rng <= 0 or atr_sum <= 0:
        return 50.0
    return 100.0 * math.log10(atr_sum / rng) / math.log10(window)


# --------------------------------------------------------------------- ADX detector
@dataclass(frozen=True)
class AdxRegimeConfig:
    adx_period: int = 14
    vol_window: int = 20
    range_window: int = 20
    adx_trend: float = 25.0  # ADX above this => trending
    adx_range: float = 18.0  # ADX below this => directionless/range
    max_bar_return: float = 0.5
    min_volume_floor: Decimal = Decimal("0")
    high_vol_threshold: float = 0.012
    expansion_ratio: float = 2.0
    compression_atr_pct: float = 0.0015

    @property
    def min_bars(self) -> int:
        return max(2 * self.adx_period + 1, self.vol_window + 1, self.range_window) + 1


class AdxRegimeDetector:
    """Regime from ADX/DMI directional movement (not a moving-average crossover)."""

    def __init__(self, config: AdxRegimeConfig | None = None) -> None:
        self.config = config or AdxRegimeConfig()

    def classify(
        self, history: Sequence[Kline], *, symbol: str | None = None, timeframe: str | None = None
    ) -> RegimeSnapshot:
        cfg = self.config
        n = len(history)
        last = history[-1] if n else None
        sym = symbol or (last.symbol if last else "")
        tf = timeframe or (str(last.timeframe) if last else "")
        ts = last.open_time if last else None
        if n < cfg.min_bars:
            return RegimeSnapshot(
                symbol=sym, timeframe=tf, timestamp=ts, regime=MarketRegime.no_trade,
                is_tradeable=False,
                reason_codes=[f"insufficient_data: bars={n} < min_bars={cfg.min_bars}"],
                features={"bars": float(n)},
            )
        highs = [float(k.high) for k in history]
        lows = [float(k.low) for k in history]
        closes = [float(k.close) for k in history]
        vols = [float(k.volume) for k in history]
        price = closes[-1]
        adx, plus_di, minus_di = adx_dmi(highs, lows, closes, period=cfg.adx_period)
        bar_returns = [closes[i] / closes[i - 1] - 1.0 for i in range(1, n) if closes[i - 1]]
        vol = _stdev(bar_returns[-cfg.vol_window :])
        tr = _true_ranges(highs, lows, closes)
        atr_pct = (_mean(tr[-cfg.adx_period :]) / price) if price else 0.0
        ranges = [highs[i] - lows[i] for i in range(n)][-cfg.range_window :]
        avg_range = _mean(ranges[:-1] or ranges)
        range_ratio = (ranges[-1] / avg_range) if avg_range > 0 else 1.0
        mean_vol = _mean(vols[-cfg.vol_window :])
        f = {
            "adx": adx, "plus_di": plus_di, "minus_di": minus_di, "realized_vol": vol,
            "atr_pct": atr_pct, "range_ratio": range_ratio,
        }

        last_ret = bar_returns[-1] if bar_returns else 0.0
        if abs(last_ret) > cfg.max_bar_return:
            return _snap(sym, tf, ts, MarketRegime.abnormal_market_no_trade,
                         [f"abnormal_gap:{abs(last_ret):.4f}"], f)
        if Decimal(str(mean_vol)) <= cfg.min_volume_floor:
            return _snap(sym, tf, ts, MarketRegime.low_liquidity_no_trade, ["low_liquidity"], f)
        if vol >= cfg.high_vol_threshold and adx < cfg.adx_range:
            return _snap(sym, tf, ts, MarketRegime.high_volatility_chop_no_trade,
                         [f"high_vol_chop: vol={vol:.4f}, adx={adx:.1f}<{cfg.adx_range}"], f)
        if adx >= cfg.adx_trend:
            up = plus_di >= minus_di
            return _snap(sym, tf, ts, MarketRegime.trend_up if up else MarketRegime.trend_down,
                         [f"adx_trend: adx={adx:.1f}>={cfg.adx_trend}, +DI={plus_di:.1f}"
                          f"{'>=' if up else '<'}-DI={minus_di:.1f}"], f)
        if range_ratio >= cfg.expansion_ratio:
            return _snap(sym, tf, ts, MarketRegime.volatility_expansion,
                         [f"expansion: range_ratio={range_ratio:.2f}"], f)
        if atr_pct <= cfg.compression_atr_pct:
            return _snap(sym, tf, ts, MarketRegime.volatility_compression,
                         [f"compression: atr_pct={atr_pct:.5f}"], f)
        if adx <= cfg.adx_range:
            return _snap(sym, tf, ts, MarketRegime.range,
                         [f"range: adx={adx:.1f}<={cfg.adx_range}"], f)
        return _snap(sym, tf, ts, MarketRegime.no_trade, ["no_confident_classification"], f)


# ------------------------------------------------------------ Choppiness detector
@dataclass(frozen=True)
class ChoppinessRegimeConfig:
    chop_window: int = 14
    donchian_window: int = 20
    vol_window: int = 20
    range_window: int = 20
    chop_trend: float = 38.2  # CI below this => trending
    chop_range: float = 61.8  # CI above this => choppy/range
    max_bar_return: float = 0.5
    min_volume_floor: Decimal = Decimal("0")
    high_vol_threshold: float = 0.012
    expansion_ratio: float = 2.0
    compression_atr_pct: float = 0.0015

    @property
    def min_bars(self) -> int:
        return max(self.chop_window + 1, self.donchian_window, self.vol_window + 1) + 1


class ChoppinessRegimeDetector:
    """Regime from the Choppiness Index (trend-vs-chop) + Donchian channel (direction)."""

    def __init__(self, config: ChoppinessRegimeConfig | None = None) -> None:
        self.config = config or ChoppinessRegimeConfig()

    def classify(
        self, history: Sequence[Kline], *, symbol: str | None = None, timeframe: str | None = None
    ) -> RegimeSnapshot:
        cfg = self.config
        n = len(history)
        last = history[-1] if n else None
        sym = symbol or (last.symbol if last else "")
        tf = timeframe or (str(last.timeframe) if last else "")
        ts = last.open_time if last else None
        if n < cfg.min_bars:
            return RegimeSnapshot(
                symbol=sym, timeframe=tf, timestamp=ts, regime=MarketRegime.no_trade,
                is_tradeable=False,
                reason_codes=[f"insufficient_data: bars={n} < min_bars={cfg.min_bars}"],
                features={"bars": float(n)},
            )
        highs = [float(k.high) for k in history]
        lows = [float(k.low) for k in history]
        closes = [float(k.close) for k in history]
        vols = [float(k.volume) for k in history]
        price = closes[-1]
        ci = choppiness_index(highs, lows, closes, window=cfg.chop_window)
        dc_hi = max(highs[-cfg.donchian_window :])
        dc_lo = min(lows[-cfg.donchian_window :])
        dc_mid = (dc_hi + dc_lo) / 2.0
        bar_returns = [closes[i] / closes[i - 1] - 1.0 for i in range(1, n) if closes[i - 1]]
        vol = _stdev(bar_returns[-cfg.vol_window :])
        tr = _true_ranges(highs, lows, closes)
        atr_pct = (_mean(tr[-cfg.chop_window :]) / price) if price else 0.0
        ranges = [highs[i] - lows[i] for i in range(n)][-cfg.range_window :]
        avg_range = _mean(ranges[:-1] or ranges)
        range_ratio = (ranges[-1] / avg_range) if avg_range > 0 else 1.0
        mean_vol = _mean(vols[-cfg.vol_window :])
        f = {
            "choppiness_index": ci, "donchian_mid": dc_mid, "realized_vol": vol,
            "atr_pct": atr_pct, "range_ratio": range_ratio,
        }

        last_ret = bar_returns[-1] if bar_returns else 0.0
        if abs(last_ret) > cfg.max_bar_return:
            return _snap(sym, tf, ts, MarketRegime.abnormal_market_no_trade,
                         [f"abnormal_gap:{abs(last_ret):.4f}"], f)
        if Decimal(str(mean_vol)) <= cfg.min_volume_floor:
            return _snap(sym, tf, ts, MarketRegime.low_liquidity_no_trade, ["low_liquidity"], f)
        if ci <= cfg.chop_trend:  # trending — direction from Donchian channel position
            up = price >= dc_mid
            return _snap(sym, tf, ts, MarketRegime.trend_up if up else MarketRegime.trend_down,
                         [f"trend: CI={ci:.1f}<={cfg.chop_trend}, "
                          f"price{'>=' if up else '<'}donchian_mid"], f)
        if range_ratio >= cfg.expansion_ratio:
            return _snap(sym, tf, ts, MarketRegime.volatility_expansion,
                         [f"expansion: range_ratio={range_ratio:.2f}"], f)
        if vol >= cfg.high_vol_threshold:
            return _snap(sym, tf, ts, MarketRegime.high_volatility_chop_no_trade,
                         [f"high_vol_chop: CI={ci:.1f}>={cfg.chop_range}, vol={vol:.4f}"], f)
        if atr_pct <= cfg.compression_atr_pct:
            return _snap(sym, tf, ts, MarketRegime.volatility_compression,
                         [f"compression: atr_pct={atr_pct:.5f}"], f)
        if ci >= cfg.chop_range:
            return _snap(sym, tf, ts, MarketRegime.range,
                         [f"range: CI={ci:.1f}>={cfg.chop_range}"], f)
        return _snap(sym, tf, ts, MarketRegime.no_trade, ["no_confident_classification"], f)


def _snap(sym, tf, ts, regime, reasons, features) -> RegimeSnapshot:  # type: ignore[no-untyped-def]
    return RegimeSnapshot(
        symbol=sym, timeframe=tf, timestamp=ts, regime=regime,
        is_tradeable=regime.is_tradeable, reason_codes=reasons, features=features,
    )
