"""RegimeTrendContinuationStrategy v1 (Phase 13).

The second serious algorithmic candidate. It is **not** a discretionary EMA-pullback or
retail trend-follower — it is a measurable, regime-aware continuation setup:

    confirmed trend regime → statistically valid pullback → continuation trigger
    → execution/cost filter → propose

Every gate is explicit, deterministic, uses only past/current candles (no look-ahead),
and emits **reason codes** + a **feature snapshot** for both entry and no-trade
outcomes. The strategy *proposes* — it never sizes risk, places orders, or contacts an
exchange; the deterministic risk engine remains the final authority.

**Disabled for demo/live by default** (`enabled_for_live = False`) until the validation
gates in ``docs/validation_gates.md`` pass.

Strict regime eligibility (Phase 11 detector, classified on the same history slice):

* ``trend_up``   → **long candidates only**
* ``trend_down`` → **short candidates only**
* every other regime is blocked (``range``, ``volatility_compression``, and all
  ``*_no_trade`` / ``no_trade`` regimes). The candidate side is *derived from the
  regime*, so a long is never produced in ``trend_down`` and a short never in
  ``trend_up``.

Known limitations (documented, **planned**): single-timeframe input only — the "15m/1h
directional slope" is approximated by medium/long-lookback slopes on the *same* series
(true higher-timeframe data, VWAP, live spread bps, order-book/liquidity depth, and a
funding estimate are not yet wired in). Volume confirmation is computed but not a hard
gate. Thresholds are round, documented defaults — **not** tuned on a sample; positive
backtests do **not** prove edge.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeConfig, RegimeDetector
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy, no_trade

_BPS = Decimal("10000")
_CHOP_REGIME = "high_volatility_chop_no_trade"


@dataclass(frozen=True)
class TrendContinuationConfig:
    """Conservative, documented defaults — **not** optimized on any sample."""

    # --- windows (bars) ----------------------------------------------------
    swing_lookback: int = 20  # window for the trend-leg swing high/low
    pullback_window: int = 5  # recent dip/bounce extreme
    atr_period: int = 14
    mid_slope_window: int = 15  # "15m" directional slope proxy
    long_slope_window: int = 40  # "1h" directional slope proxy
    short_mean_window: int = 5  # short rolling mean (continuation reclaim)
    vol_window: int = 20  # realized-vol window (chop/instability)
    # --- trend confirmation ------------------------------------------------
    trend_slope_min: float = 0.0  # mid-slope must clear this (per-bar fraction)
    # --- pullback (ATR-normalized) -----------------------------------------
    min_pullback_atr: float = 0.5  # shallower => chasing
    max_pullback_atr: float = 1.5  # deeper => trend likely broken
    # --- continuation trigger ----------------------------------------------
    body_strength_min: float = 0.5  # |close-open| / (high-low)
    close_location_min: float = 0.6  # close near the trend-side extreme
    # --- exhaustion / chop -------------------------------------------------
    max_extension_atr: float = 2.5  # close too far from short mean => exhausted
    chop_vol_max: float = 0.012  # realized vol above this => unstable/chop
    # --- stop / target -----------------------------------------------------
    stop_atr_buffer: Decimal = Decimal("0.25")  # beyond the pullback extreme
    target_rr: Decimal = Decimal("1.5")  # planned reward/risk
    min_stop_pct: Decimal = Decimal("0.002")  # reject tighter (fees dominate)
    max_stop_pct: Decimal = Decimal("0.05")  # reject wider (risk too large)
    # --- execution / cost filter (conservative config assumptions) ---------
    taker_fee_bps: Decimal = Decimal("5.5")
    spread_bps: Decimal = Decimal("2")  # FULL bid/ask spread
    slippage_bps: Decimal = Decimal("2")
    max_spread_bps: Decimal = Decimal("8")
    min_expected_move_pct: Decimal = Decimal("0.003")
    cost_buffer_mult: Decimal = Decimal("2.0")
    # --- sides -------------------------------------------------------------
    allow_long: bool = True
    allow_short: bool = True

    @property
    def round_trip_cost_rate(self) -> Decimal:
        half_spread = (self.spread_bps / Decimal("2")) / _BPS
        per_side = (self.taker_fee_bps / _BPS) + half_spread + (self.slippage_bps / _BPS)
        return per_side * Decimal("2")

    @property
    def min_bars(self) -> int:
        return (
            max(
                self.swing_lookback + self.pullback_window + 2,
                self.atr_period + 1,
                self.mid_slope_window + 1,
                self.long_slope_window + 1,
                self.short_mean_window + 1,
                self.vol_window + 1,
                RegimeConfig().min_bars,
            )
            + 1
        )


def _f(value: Decimal) -> float:
    return float(value)


def _mean_dec(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal("0")) / Decimal(len(values)) if values else Decimal("0")


class RegimeTrendContinuationStrategy(Strategy):
    name = "regime_trend_continuation"
    version = "0.1.0"
    enabled_for_live = False  # gated until validation passes

    def __init__(
        self,
        config: TrendContinuationConfig | None = None,
        *,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        self.config = config or TrendContinuationConfig()
        self.regime_detector = regime_detector or RegimeDetector()

    # --------------------------------------------------------------- params
    def params(self) -> dict[str, str]:
        c = self.config
        return {
            "swing_lookback": str(c.swing_lookback),
            "pullback_window": str(c.pullback_window),
            "atr_period": str(c.atr_period),
            "mid_slope_window": str(c.mid_slope_window),
            "long_slope_window": str(c.long_slope_window),
            "short_mean_window": str(c.short_mean_window),
            "vol_window": str(c.vol_window),
            "trend_slope_min": str(c.trend_slope_min),
            "min_pullback_atr": str(c.min_pullback_atr),
            "max_pullback_atr": str(c.max_pullback_atr),
            "body_strength_min": str(c.body_strength_min),
            "close_location_min": str(c.close_location_min),
            "max_extension_atr": str(c.max_extension_atr),
            "chop_vol_max": str(c.chop_vol_max),
            "stop_atr_buffer": str(c.stop_atr_buffer),
            "target_rr": str(c.target_rr),
            "min_stop_pct": str(c.min_stop_pct),
            "max_stop_pct": str(c.max_stop_pct),
            "taker_fee_bps": str(c.taker_fee_bps),
            "spread_bps": str(c.spread_bps),
            "slippage_bps": str(c.slippage_bps),
            "max_spread_bps": str(c.max_spread_bps),
            "min_expected_move_pct": str(c.min_expected_move_pct),
            "cost_buffer_mult": str(c.cost_buffer_mult),
            "allow_long": str(c.allow_long),
            "allow_short": str(c.allow_short),
        }

    @property
    def warmup(self) -> int:
        return self.config.min_bars

    # ------------------------------------------------------------- evaluate
    def evaluate(self, history: Sequence[Kline]) -> Signal:
        cfg = self.config

        if len(history) < self.warmup:
            return no_trade(
                ["insufficient_warmup"],
                rationale=f"need {self.warmup} bars, have {len(history)}",
            )

        feats = self._features(history)
        if (feats["atr"] or 0.0) <= 0.0:
            return no_trade(["missing_required_data"], features=feats)

        regime = self.regime_detector.classify(history).regime.value
        snap = dict(feats)

        # 1) Chop / blocked regimes (strict eligibility).
        if regime == _CHOP_REGIME:
            return no_trade(["high_volatility_chop"], features=snap, regime=regime)
        if regime not in ("trend_up", "trend_down"):
            return no_trade(["blocked_regime"], features=snap, regime=regime)

        # 2) Side is *derived from the regime* — never long in a downtrend, etc.
        side = SignalType.long if regime == "trend_up" else SignalType.short
        if side is SignalType.long and not cfg.allow_long:
            return no_trade(["wrong_side_for_regime"], features=snap, regime=regime)
        if side is SignalType.short and not cfg.allow_short:
            return no_trade(["wrong_side_for_regime"], features=snap, regime=regime)
        is_long = side is SignalType.long

        # 3) Trend confirmation (slopes + price vs long mean must agree with the side).
        mid_slope = feats["trend_slope_mid"] or 0.0
        long_slope = feats["trend_slope_long"] or 0.0
        close = history[-1].close
        sma_long = Decimal(str(feats["sma_long"]))
        if is_long:
            trend_ok = (
                mid_slope > cfg.trend_slope_min and long_slope >= 0.0 and close > sma_long
            )
        else:
            trend_ok = (
                mid_slope < -cfg.trend_slope_min and long_slope <= 0.0 and close < sma_long
            )
        if not trend_ok:
            return no_trade(["trend_not_confirmed"], features=snap, regime=regime)

        # 4) Realized-vol instability (chop) even inside a trend regime.
        if (feats["realized_vol"] or 0.0) > cfg.chop_vol_max:
            return no_trade(["high_volatility_chop"], features=snap, regime=regime)

        # 5) Pullback depth (ATR-normalized), measured from the trend-leg swing.
        depth_key = "pullback_depth_atr_long" if is_long else "pullback_depth_atr_short"
        depth_atr = feats[depth_key] or 0.0
        if depth_atr < cfg.min_pullback_atr:
            return no_trade(["pullback_too_shallow"], features=snap, regime=regime)
        if depth_atr > cfg.max_pullback_atr:
            return no_trade(["pullback_too_deep"], features=snap, regime=regime)

        # 6) Continuation trigger: strong close in the trend direction that breaks the
        #    minor pullback structure and reclaims the short mean (not a wick/touch).
        if not self._continuation_confirmed(history, feats, is_long=is_long):
            return no_trade(["continuation_not_confirmed"], features=snap, regime=regime)

        # 7) Exhaustion: price overextended from the short mean after the trigger.
        extension_atr = abs(feats["extension_atr"] or 0.0)
        if extension_atr > cfg.max_extension_atr:
            return no_trade(["trend_exhaustion_detected"], features=snap, regime=regime)

        # 8) Explicit structural stop / target.
        atr = Decimal(str(feats["atr"]))
        buffer = cfg.stop_atr_buffer * atr
        entry = close
        if is_long:
            pullback_extreme = Decimal(str(feats["pullback_low"]))
            stop = pullback_extreme - buffer
        else:
            pullback_extreme = Decimal(str(feats["pullback_high"]))
            stop = pullback_extreme + buffer
        risk = abs(entry - stop)
        if risk <= 0:
            return no_trade(["stop_distance_invalid"], features=snap, regime=regime)
        stop_pct = risk / entry
        if stop_pct < cfg.min_stop_pct or stop_pct > cfg.max_stop_pct:
            return no_trade(["stop_distance_invalid"], features=snap, regime=regime)
        reward = cfg.target_rr * risk
        target = entry + reward if is_long else entry - reward

        # 9) Execution / cost filter.
        if cfg.spread_bps > cfg.max_spread_bps:
            return no_trade(["spread_too_high"], features=snap, regime=regime)
        expected_move = abs(target - entry) / entry
        if expected_move < cfg.min_expected_move_pct:
            return no_trade(["expected_move_too_small"], features=snap, regime=regime)
        if expected_move < cfg.round_trip_cost_rate * cfg.cost_buffer_mult:
            return no_trade(["cost_buffer_not_met"], features=snap, regime=regime)

        planned_rr = abs(target - entry) / risk
        snap["expected_move_pct"] = _f(expected_move)
        snap["round_trip_cost_pct"] = _f(cfg.round_trip_cost_rate)
        snap["planned_rr"] = _f(planned_rr)
        snap["stop_pct"] = _f(stop_pct)
        return Signal(
            type=side,
            stop_loss=stop,
            take_profit=target,
            rationale=f"{regime} trend continuation ({side.value})",
            reason_codes=(
                "trend_confirmed",
                "pullback_valid",
                "continuation_confirmed",
                "cost_buffer_met",
            ),
            features=snap,
            regime=regime,
            expected_move=expected_move,
            planned_rr=planned_rr,
        )

    # ------------------------------------------------------ continuation
    def _continuation_confirmed(
        self, history: Sequence[Kline], feats: dict[str, float | None], *, is_long: bool
    ) -> bool:
        cfg = self.config
        cur = history[-1]
        prev = history[-2]
        body_ok = (feats["body_strength"] or 0.0) >= cfg.body_strength_min
        loc_ok = (feats["close_location"] or 0.0) >= cfg.close_location_min
        short_mean = Decimal(str(feats["short_mean"]))
        if is_long:
            directional = cur.close > cur.open
            reclaim = cur.close > short_mean
            structure_break = cur.close > prev.high  # breaks minor pullback structure
        else:
            directional = cur.close < cur.open
            reclaim = cur.close < short_mean
            structure_break = cur.close < prev.low
        return bool(body_ok and loc_ok and directional and reclaim and structure_break)

    # ------------------------------------------------------------- features
    def _features(self, history: Sequence[Kline]) -> dict[str, float | None]:
        cfg = self.config
        n = len(history)
        highs = [k.high for k in history]
        lows = [k.low for k in history]
        opens = [k.open for k in history]
        closes = [k.close for k in history]
        vols = [float(k.volume) for k in history]
        price = closes[-1]

        # ATR (Decimal), computed **excluding the current bar** so the continuation
        # bar's own (often large) range doesn't change how the *prior* pullback's depth
        # is normalized — pullback validity must not depend on the trigger bar's size.
        trs: list[Decimal] = [Decimal("0")]
        for i in range(1, n):
            trs.append(
                max(
                    highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]),
                )
            )
        atr = _mean_dec(trs[-(cfg.atr_period + 1) : -1])

        # Pullback = retracement of the trend leg, measured **excluding** the current
        # (continuation) bar. The leg's swing extreme comes from the bars *before* the
        # pullback window; the pullback extreme from the pullback window itself. This
        # measures the actual retracement — not raw trend travel — so a clean,
        # uninterrupted trend reads as a (too-)shallow pullback rather than a deep one.
        pw = cfg.pullback_window
        pullback_low = min(lows[-(pw + 1) : -1])
        pullback_high = max(highs[-(pw + 1) : -1])
        leg_highs = highs[-(cfg.swing_lookback + pw + 1) : -(pw + 1)]
        leg_lows = lows[-(cfg.swing_lookback + pw + 1) : -(pw + 1)]
        swing_high = max(leg_highs)
        swing_low = min(leg_lows)
        depth_long = swing_high - pullback_low
        depth_short = pullback_high - swing_low
        depth_long_atr = float(depth_long / atr) if atr > 0 else 0.0
        depth_short_atr = float(depth_short / atr) if atr > 0 else 0.0

        # Directional slopes (same-series proxies for 15m / 1h).
        def slope(window: int) -> float:
            sma_now = _mean_dec(closes[-window:])
            sma_prev = _mean_dec(closes[-(window + 1) : -1])
            return float((sma_now - sma_prev) / price) if price else 0.0

        trend_slope_mid = slope(cfg.mid_slope_window)
        trend_slope_long = slope(cfg.long_slope_window)
        sma_long = _mean_dec(closes[-cfg.long_slope_window :])
        short_mean = _mean_dec(closes[-cfg.short_mean_window :])

        # Current (continuation) bar geometry.
        cur_high, cur_low, cur_open, cur_close = highs[-1], lows[-1], opens[-1], closes[-1]
        cur_range = cur_high - cur_low
        body = abs(cur_close - cur_open)
        body_strength = float(body / cur_range) if cur_range > 0 else 0.0
        # Close location toward the most recent move's extreme (up => near high).
        if cur_close >= cur_open:
            close_location = float((cur_close - cur_low) / cur_range) if cur_range > 0 else 0.0
        else:
            close_location = float((cur_high - cur_close) / cur_range) if cur_range > 0 else 0.0
        extension_atr = float((cur_close - short_mean) / atr) if atr > 0 else 0.0

        # Realized vol (instability) over the recent window.
        rets = [float(closes[i] / closes[i - 1] - 1) for i in range(1, n) if closes[i - 1] != 0]
        realized_vol = statistics.pstdev(rets[-cfg.vol_window :]) if len(rets) >= 2 else 0.0

        # Volume: pullback mean vs current (optional confirmation; None if degenerate).
        pb_vols = vols[-cfg.pullback_window : -1] or vols[-cfg.pullback_window :]
        pb_vol_mean = sum(pb_vols) / len(pb_vols) if pb_vols else 0.0
        volume_ratio = (vols[-1] / pb_vol_mean) if pb_vol_mean > 0 else None

        return {
            "atr": _f(atr),
            "swing_high": _f(swing_high),
            "swing_low": _f(swing_low),
            "pullback_low": _f(pullback_low),
            "pullback_high": _f(pullback_high),
            "pullback_depth_atr_long": depth_long_atr,
            "pullback_depth_atr_short": depth_short_atr,
            "trend_slope_mid": trend_slope_mid,
            "trend_slope_long": trend_slope_long,
            "sma_long": _f(sma_long),
            "short_mean": _f(short_mean),
            "body_strength": body_strength,
            "close_location": close_location,
            "extension_atr": extension_atr,
            "realized_vol": realized_vol,
            "volume_ratio": volume_ratio,
            "spread_bps": _f(cfg.spread_bps),
            "session_hour": float(history[-1].open_time.hour),
        }
