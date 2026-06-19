"""Rule-based market regime detector (Phase 11).

Deterministic and **no-look-ahead**: a classification uses only the candle history
passed to it (oldest→newest, ending at the current closed candle), so appending
future candles never changes a past classification. Features are analytical floats
(returns/volatility/ratios — not money), computed from OHLCV only.

Thresholds are explicit and configurable with conservative defaults. They are
**not** tuned/optimized on a sample — they are round, documented values.

Planned features that need data beyond OHLCV (spread bps, VWAP distance, funding
proximity, order-book/liquidity) are documented as **planned**; liquidity uses a
volume floor for now.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Kline


class _HasMinBars(Protocol):
    @property
    def min_bars(self) -> int: ...


@runtime_checkable
class RegimeDetectorProtocol(Protocol):
    """Classifies a candle window into a regime (so alternative detectors can plug in)."""

    @property
    def config(self) -> _HasMinBars: ...  # read-only => covariant, so any *Config subtype matches

    def classify(
        self,
        history: Sequence[Kline],
        *,
        symbol: str | None = ...,
        timeframe: str | None = ...,
    ) -> RegimeSnapshot: ...


@dataclass(frozen=True)
class RegimeConfig:
    # --- feature windows (bars) -------------------------------------------
    trend_fast: int = 5
    trend_slow: int = 20
    atr_period: int = 14
    vol_window: int = 20
    range_window: int = 20
    ema_period: int = 20
    wick_window: int = 5
    # --- classification thresholds (conservative, documented; not tuned) ---
    max_bar_return: float = 0.5  # |1-bar return| above this => abnormal gap
    min_volume_floor: Decimal = Decimal("0")  # recent mean volume <= this => illiquid
    high_vol_threshold: float = 0.012  # per-bar realized vol => "high vol"
    trend_threshold: float = 0.004  # |sma_fast-sma_slow|/price => trend
    range_trend_max: float = 0.004  # |trend| below this => directionless
    chop_body_max: float = 0.35  # mean body/range below this => wicky/chop
    expansion_ratio: float = 2.0  # current range / avg range >= this => expansion
    compression_atr_pct: float = 0.0015  # ATR/price <= this => compression
    compression_ratio: float = 0.6  # current range / avg range <= this => compression

    @property
    def min_bars(self) -> int:
        return (
            max(
                self.trend_slow,
                self.atr_period + 1,
                self.vol_window + 1,
                self.range_window,
                self.ema_period + 1,
            )
            + 1
        )


@dataclass(frozen=True)
class RegimeSnapshot:
    symbol: str
    timeframe: str
    timestamp: datetime | None
    regime: MarketRegime
    is_tradeable: bool
    reason_codes: list[str] = field(default_factory=list)
    features: dict[str, float | None] = field(default_factory=dict)
    confidence: float | None = None  # rule-based v1: no probabilistic score

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "regime": self.regime.value,
            "is_tradeable": self.is_tradeable,
            "reason_codes": list(self.reason_codes),
            "features": dict(self.features),
            "confidence": self.confidence,
        }


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _stdev(values: Sequence[float]) -> float:
    return statistics.pstdev(values) if len(values) >= 2 else 0.0


def _ema(values: Sequence[float], period: int) -> list[float]:
    alpha = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1 - alpha) * out[-1])
    return out


class RegimeDetector:
    def __init__(self, config: RegimeConfig | None = None) -> None:
        self.config = config or RegimeConfig()

    # ------------------------------------------------------------- features
    def _compute_features(self, history: Sequence[Kline]) -> dict[str, float | None]:
        cfg = self.config
        closes = [float(k.close) for k in history]
        highs = [float(k.high) for k in history]
        lows = [float(k.low) for k in history]
        opens = [float(k.open) for k in history]
        vols = [float(k.volume) for k in history]
        n = len(history)
        price = closes[-1]

        def ret(bars: int) -> float | None:
            return (
                (closes[-1] / closes[-1 - bars] - 1.0) if n > bars and closes[-1 - bars] else None
            )

        bar_returns = [closes[i] / closes[i - 1] - 1.0 for i in range(1, n) if closes[i - 1]]
        realized_vol = _stdev(bar_returns[-cfg.vol_window :])

        true_ranges = [
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            for i in range(1, n)
        ]
        atr = _mean(true_ranges[-cfg.atr_period :])
        atr_pct = atr / price if price else 0.0

        ranges = [highs[i] - lows[i] for i in range(n)][-cfg.range_window :]
        current_range = ranges[-1]
        prior_ranges = ranges[:-1] or ranges
        avg_range = _mean(prior_ranges)
        range_ratio = (current_range / avg_range) if avg_range > 0 else 1.0

        sma_fast = _mean(closes[-cfg.trend_fast :])
        sma_slow = _mean(closes[-cfg.trend_slow :])
        trend_strength = (sma_fast - sma_slow) / price if price else 0.0

        ema = _ema(closes, cfg.ema_period)
        ema_slope = (ema[-1] - ema[-2]) / price if len(ema) >= 2 and price else 0.0

        body_ratios = [
            (abs(closes[i] - opens[i]) / (highs[i] - lows[i])) if highs[i] > lows[i] else 1.0
            for i in range(n)
        ][-cfg.wick_window :]
        body_to_wick = _mean(body_ratios)

        vol_window = vols[-cfg.vol_window :]
        vol_std = _stdev(vol_window)
        volume_zscore = ((vols[-1] - _mean(vol_window)) / vol_std) if vol_std > 0 else 0.0
        recent_mean_volume = _mean(vol_window)

        return {
            "return_1": ret(1),
            "return_5": ret(5),
            "return_15": ret(15),
            "return_60": ret(60),
            "realized_vol": realized_vol,
            "atr": atr,
            "atr_pct": atr_pct,
            "range_ratio": range_ratio,
            "trend_strength": trend_strength,
            "ema_slope": ema_slope,
            "body_to_wick": body_to_wick,
            "volume_zscore": volume_zscore,
            "recent_mean_volume": recent_mean_volume,
            "last_bar_return": ret(1),
            "session_hour": float(history[-1].open_time.hour),
        }

    # ------------------------------------------------------------- classify
    def classify(
        self,
        history: Sequence[Kline],
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
    ) -> RegimeSnapshot:
        cfg = self.config
        n = len(history)
        if n == 0:
            return RegimeSnapshot(
                symbol=symbol or "",
                timeframe=timeframe or "",
                timestamp=None,
                regime=MarketRegime.no_trade,
                is_tradeable=False,
                reason_codes=["insufficient_data: no candles"],
                features={"bars": 0.0},
            )

        last = history[-1]
        sym = symbol or last.symbol
        tf = timeframe or str(last.timeframe)
        ts = last.open_time

        if n < cfg.min_bars:
            return RegimeSnapshot(
                symbol=sym,
                timeframe=tf,
                timestamp=ts,
                regime=MarketRegime.no_trade,
                is_tradeable=False,
                reason_codes=[f"insufficient_data: bars={n} < min_bars={cfg.min_bars}"],
                features={"bars": float(n), "last_close": float(last.close)},
            )

        f = self._compute_features(history)
        regime, reasons = self._classify_from_features(f)
        return RegimeSnapshot(
            symbol=sym,
            timeframe=tf,
            timestamp=ts,
            regime=regime,
            is_tradeable=regime.is_tradeable,
            reason_codes=reasons,
            features=f,
        )

    def _classify_from_features(self, f: dict[str, float | None]) -> tuple[MarketRegime, list[str]]:
        cfg = self.config
        trend = f["trend_strength"] or 0.0
        vol = f["realized_vol"] or 0.0
        atr_pct = f["atr_pct"] or 0.0
        range_ratio = f["range_ratio"] or 1.0
        body = f["body_to_wick"] or 1.0
        last_return = f["last_bar_return"] or 0.0
        mean_volume = f["recent_mean_volume"] or 0.0

        # 1) Abnormal data — an extreme one-bar gap (worst case, blocks trading).
        if abs(last_return) > cfg.max_bar_return:
            return MarketRegime.abnormal_market_no_trade, [
                f"abnormal_gap: |last_bar_return|={abs(last_return):.4f} > {cfg.max_bar_return}"
            ]
        # 2) Low liquidity — recent volume at/below the floor (spread/order-book TBD).
        if Decimal(str(mean_volume)) <= cfg.min_volume_floor:
            return MarketRegime.low_liquidity_no_trade, [
                f"low_liquidity: recent_mean_volume={mean_volume:.6f} <= {cfg.min_volume_floor}"
            ]
        # 3) High-volatility chop — high vol, weak direction, large wicks.
        if (
            vol >= cfg.high_vol_threshold
            and abs(trend) < cfg.range_trend_max
            and body < cfg.chop_body_max
        ):
            return MarketRegime.high_volatility_chop_no_trade, [
                f"high_vol_chop: vol={vol:.4f}>={cfg.high_vol_threshold}",
                f"weak_trend: |trend|={abs(trend):.4f}<{cfg.range_trend_max}",
                f"wicky: body_to_wick={body:.3f}<{cfg.chop_body_max}",
            ]
        # 4) Strong directional trend.
        if trend >= cfg.trend_threshold:
            return MarketRegime.trend_up, [f"trend_up: trend={trend:.4f}>={cfg.trend_threshold}"]
        if trend <= -cfg.trend_threshold:
            return MarketRegime.trend_down, [
                f"trend_down: trend={trend:.4f}<=-{cfg.trend_threshold}"
            ]
        # 5) Volatility expansion (range much wider than average, no strong trend).
        if range_ratio >= cfg.expansion_ratio:
            return MarketRegime.volatility_expansion, [
                f"expansion: range_ratio={range_ratio:.2f}>={cfg.expansion_ratio}"
            ]
        # 6) Volatility compression (very low ATR or narrowing range).
        if atr_pct <= cfg.compression_atr_pct or range_ratio <= cfg.compression_ratio:
            return MarketRegime.volatility_compression, [
                f"compression: atr_pct={atr_pct:.5f}<={cfg.compression_atr_pct}"
                f" or range_ratio={range_ratio:.2f}<={cfg.compression_ratio}"
            ]
        # 7) Range — directionless, bounded volatility.
        if abs(trend) < cfg.range_trend_max and vol < cfg.high_vol_threshold:
            return MarketRegime.range, [
                f"range: |trend|={abs(trend):.4f}<{cfg.range_trend_max}",
                f"bounded_vol: vol={vol:.4f}<{cfg.high_vol_threshold}",
            ]
        # 8) No confident classification.
        return MarketRegime.no_trade, ["no_confident_classification"]
