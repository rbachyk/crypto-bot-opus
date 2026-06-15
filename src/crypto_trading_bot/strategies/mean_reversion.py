"""RangeMeanReversionVWAPStrategy v1 (Phase 15) — DISABLED-by-default challenger.

The third candidate, and the first *countertrend* one. It exists only to test whether
ETHUSDT has a measurable, cost-aware mean-reversion edge **in range / low-trend regimes
only**. Concept:

    range regime → price stretched from VWAP/mean → failed continuation (rejection)
    → bounded revert toward VWAP/mean → execution/cost filter → propose

It is a **challenger**: registered ``backtest_only`` (Phase 14 registry) so the router
keeps it out of paper/shadow/demo/live, and ``enabled_for_live = False``. It proposes a
**single, bounded** trade per valid setup and the deterministic risk engine sizes/approves
it. The flow stays: regime detector → router → proposal → risk engine → execution.

**Hard prohibitions (constitutional — there is deliberately no code for any of these):**
no averaging down, no martingale, no grid escalation, no adding to a losing position, no
leverage escalation after a loss, no automatic recovery logic. The strategy is stateless:
``evaluate`` returns at most one :class:`Signal` and holds no position memory.

Regime eligibility: **only** ``range`` (a low-trend/directionless regime). Blocked in
``trend_up`` / ``trend_down`` (trend), ``volatility_expansion``,
``volatility_compression``, and all ``*_no_trade`` / ``no_trade`` regimes. A short is
never produced merely because price is high in an uptrend, nor a long because price is
low in a downtrend — the regime gate forbids it.

Known limitations (documented, **planned**): VWAP is a *rolling* volume-weighted average
over ``vwap_window`` bars (true session-anchored VWAP, band/keltner deviation, live
spread bps, order-book/liquidity depth, and a funding estimate are not yet wired in). If
volume is unavailable the strategy falls back to a rolling mean (the fallback is explicit
and flagged in the feature snapshot). Thresholds are round, documented defaults — **not**
tuned on a sample; positive backtests do **not** prove edge.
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


@dataclass(frozen=True)
class RangeMeanReversionConfig:
    """Conservative, documented defaults — **not** optimized on any sample."""

    # --- windows (bars) ----------------------------------------------------
    vwap_window: int = 20  # rolling VWAP / mean lookback
    range_window: int = 20  # recent range high/low + midpoint
    atr_period: int = 14
    trend_fast: int = 5  # trend-strength (same definition as the regime detector)
    trend_slow: int = 20
    vol_window: int = 20
    rejection_lookback: int = 3  # "new extreme" reference for a failed continuation
    # --- mean-deviation stretch -------------------------------------------
    min_deviation_atr: float = 0.8  # |close - VWAP| / ATR must exceed this
    max_trend_strength: float = 0.004  # |sma_fast - sma_slow| / price must stay below
    # --- failed-continuation / rejection ----------------------------------
    min_wick_ratio: float = 0.4  # rejection wick / bar range
    min_close_location: float = 0.5  # close in the upper/lower half of its own bar
    # --- stop / target -----------------------------------------------------
    stop_atr_buffer: Decimal = Decimal("0.25")  # beyond the rejection extreme
    min_stop_pct: Decimal = Decimal("0.002")  # reject tighter (fees dominate)
    max_stop_pct: Decimal = Decimal("0.05")  # reject wider (risk too large)
    min_rr: Decimal = Decimal("1.0")  # planned reward/risk floor
    # --- execution / cost filter (conservative config assumptions) ---------
    taker_fee_bps: Decimal = Decimal("5.5")
    spread_bps: Decimal = Decimal("2")  # FULL bid/ask spread
    slippage_bps: Decimal = Decimal("2")
    max_spread_bps: Decimal = Decimal("8")
    min_expected_move_pct: Decimal = Decimal("0.003")
    cost_buffer_mult: Decimal = Decimal("2.0")

    @property
    def round_trip_cost_rate(self) -> Decimal:
        half_spread = (self.spread_bps / Decimal("2")) / _BPS
        per_side = (self.taker_fee_bps / _BPS) + half_spread + (self.slippage_bps / _BPS)
        return per_side * Decimal("2")

    @property
    def min_bars(self) -> int:
        return (
            max(
                self.vwap_window,
                self.range_window,
                self.atr_period + 1,
                self.trend_slow,
                self.vol_window + 1,
                self.rejection_lookback + 1,
                RegimeConfig().min_bars,
            )
            + 1
        )


def _f(value: Decimal) -> float:
    return float(value)


def _mean_dec(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal("0")) / Decimal(len(values)) if values else Decimal("0")


class RangeMeanReversionVWAPStrategy(Strategy):
    name = "range_mean_reversion_vwap"
    version = "0.1.0"
    enabled_for_live = False  # disabled-by-default challenger

    def __init__(
        self,
        config: RangeMeanReversionConfig | None = None,
        *,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        self.config = config or RangeMeanReversionConfig()
        self.regime_detector = regime_detector or RegimeDetector()

    # --------------------------------------------------------------- params
    def params(self) -> dict[str, str]:
        c = self.config
        return {
            "vwap_window": str(c.vwap_window),
            "range_window": str(c.range_window),
            "atr_period": str(c.atr_period),
            "trend_fast": str(c.trend_fast),
            "trend_slow": str(c.trend_slow),
            "vol_window": str(c.vol_window),
            "rejection_lookback": str(c.rejection_lookback),
            "min_deviation_atr": str(c.min_deviation_atr),
            "max_trend_strength": str(c.max_trend_strength),
            "min_wick_ratio": str(c.min_wick_ratio),
            "min_close_location": str(c.min_close_location),
            "stop_atr_buffer": str(c.stop_atr_buffer),
            "min_stop_pct": str(c.min_stop_pct),
            "max_stop_pct": str(c.max_stop_pct),
            "min_rr": str(c.min_rr),
            "taker_fee_bps": str(c.taker_fee_bps),
            "spread_bps": str(c.spread_bps),
            "slippage_bps": str(c.slippage_bps),
            "max_spread_bps": str(c.max_spread_bps),
            "min_expected_move_pct": str(c.min_expected_move_pct),
            "cost_buffer_mult": str(c.cost_buffer_mult),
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
        if (feats["vwap"] or 0.0) <= 0.0:
            return no_trade(["vwap_or_mean_unavailable"], features=feats)

        regime = self.regime_detector.classify(history).regime.value
        snap = dict(feats)

        # 1) Strict regime eligibility — range only.
        if regime in ("trend_up", "trend_down"):
            return no_trade(["trend_regime_blocked"], features=snap, regime=regime)
        if regime == "volatility_expansion":
            return no_trade(["volatility_expansion_blocked"], features=snap, regime=regime)
        if regime != "range":
            return no_trade(["blocked_regime"], features=snap, regime=regime)

        # 2) Mean-deviation stretch. Side comes from where the (entry) close sits versus
        #    VWAP — below => long, above => short — but the *stretch* is measured at the
        #    rejection **extreme** (the low for a long, the high for a short), i.e. how
        #    far price actually reached from the mean before rejecting, normalized by ATR.
        vwap = Decimal(str(feats["vwap"]))
        atr = Decimal(str(feats["atr"]))
        cur = history[-1]
        if cur.close < vwap:
            side, stretch = SignalType.long, (vwap - cur.low) / atr
        else:
            side, stretch = SignalType.short, (cur.high - vwap) / atr
        stretch_atr = float(stretch)
        snap["stretch_atr"] = stretch_atr
        if stretch_atr < cfg.min_deviation_atr:
            return no_trade(["deviation_too_small"], features=snap, regime=regime)
        is_long = side is SignalType.long

        # 3) Trend strength must stay low even inside a range regime.
        if abs(feats["trend_strength"] or 0.0) > cfg.max_trend_strength:
            return no_trade(["trend_strength_too_high"], features=snap, regime=regime)

        # 4) Failed continuation / rejection confirmation (never just a band touch).
        if not self._rejection_confirmed(history, feats, is_long=is_long):
            return no_trade(["failed_reversal_not_confirmed"], features=snap, regime=regime)

        # 5) Hard stop beyond the rejection extreme; target = VWAP/mean (bounded).
        buffer = cfg.stop_atr_buffer * atr
        entry = cur.close
        if is_long:
            stop = cur.low - buffer
            target = vwap
        else:
            stop = cur.high + buffer
            target = vwap
        risk = abs(entry - stop)
        if risk <= 0:
            return no_trade(["stop_distance_invalid"], features=snap, regime=regime)
        stop_pct = risk / entry
        if stop_pct < cfg.min_stop_pct or stop_pct > cfg.max_stop_pct:
            return no_trade(["stop_distance_invalid"], features=snap, regime=regime)
        # Target must sit on the profitable side of entry (revert toward the mean).
        if (is_long and target <= entry) or (not is_long and target >= entry):
            return no_trade(["risk_reward_invalid"], features=snap, regime=regime)
        planned_rr = abs(target - entry) / risk
        if planned_rr < cfg.min_rr:
            return no_trade(["risk_reward_invalid"], features=snap, regime=regime)

        # 6) Execution / cost filter.
        if cfg.spread_bps > cfg.max_spread_bps:
            return no_trade(["spread_too_high"], features=snap, regime=regime)
        expected_move = abs(target - entry) / entry
        if expected_move < cfg.min_expected_move_pct:
            return no_trade(["expected_move_too_small"], features=snap, regime=regime)
        if expected_move < cfg.round_trip_cost_rate * cfg.cost_buffer_mult:
            return no_trade(["cost_buffer_not_met"], features=snap, regime=regime)

        snap["expected_move_pct"] = _f(expected_move)
        snap["round_trip_cost_pct"] = _f(cfg.round_trip_cost_rate)
        snap["planned_rr"] = _f(planned_rr)
        snap["stop_pct"] = _f(stop_pct)
        return Signal(
            type=side,
            stop_loss=stop,
            take_profit=target,
            rationale=f"range mean-reversion toward VWAP ({side.value})",
            reason_codes=(
                "range_regime_confirmed",
                "mean_deviation_stretched",
                "failed_continuation_confirmed",
                "cost_buffer_met",
            ),
            features=snap,
            regime=regime,
            expected_move=expected_move,
            planned_rr=planned_rr,
        )

    # ----------------------------------------------------- rejection check
    def _rejection_confirmed(
        self, history: Sequence[Kline], feats: dict[str, float | None], *, is_long: bool
    ) -> bool:
        """A *failed* continuation: a poke to a new extreme that closes back with a wick.

        Long: price pokes to a new recent low but closes up with a long lower wick.
        Short: price pokes to a new recent high but closes down with a long upper wick.
        A mere band touch is never enough — there must be a rejection.
        """
        cfg = self.config
        cur = history[-1]
        prior = history[-(cfg.rejection_lookback + 1) : -1]
        rng = cur.high - cur.low
        if rng <= 0:
            return False
        body_low = min(cur.open, cur.close)
        body_high = max(cur.open, cur.close)
        if is_long:
            poked_below = cur.low < min(k.low for k in prior)  # failed downside continuation
            closed_up = cur.close > cur.open  # bullish rejection bar
            lower_wick_ratio = float((body_low - cur.low) / rng)  # long lower wick
            close_location = float((cur.close - cur.low) / rng)  # closed in the upper part
            return bool(
                poked_below
                and closed_up
                and lower_wick_ratio >= cfg.min_wick_ratio
                and close_location >= cfg.min_close_location
            )
        poked_above = cur.high > max(k.high for k in prior)  # failed upside continuation
        closed_down = cur.close < cur.open  # bearish rejection bar
        upper_wick_ratio = float((cur.high - body_high) / rng)  # long upper wick
        close_location = float((cur.high - cur.close) / rng)  # closed in the lower part
        return bool(
            poked_above
            and closed_down
            and upper_wick_ratio >= cfg.min_wick_ratio
            and close_location >= cfg.min_close_location
        )

    # ------------------------------------------------------------- features
    def _features(self, history: Sequence[Kline]) -> dict[str, float | None]:
        cfg = self.config
        n = len(history)
        highs = [k.high for k in history]
        lows = [k.low for k in history]
        closes = [k.close for k in history]
        vols = [k.volume for k in history]
        price = closes[-1]

        # ATR (Decimal), computed **excluding the current bar** so the rejection bar's
        # own (large) spike does not inflate the denominator used to normalize how far
        # price stretched from the mean — the stretch is measured against the range's
        # *typical* volatility, not the spike itself.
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

        # Rolling VWAP (volume-weighted typical price); fall back to a rolling mean when
        # volume is unavailable. The fallback is explicit and flagged.
        w = cfg.vwap_window
        typicals = [(highs[i] + lows[i] + closes[i]) / Decimal("3") for i in range(n)][-w:]
        win_vols = vols[-w:]
        vol_sum = sum(win_vols, Decimal("0"))
        if vol_sum > 0:
            vwap = (
                sum((t * v for t, v in zip(typicals, win_vols, strict=True)), Decimal("0"))
                / vol_sum
            )
            vwap_available = 1.0
        else:
            vwap = _mean_dec(closes[-w:])
            vwap_available = 0.0
        deviation = price - vwap
        deviation_atr = float(deviation / atr) if atr > 0 else 0.0

        # Rolling z-score of close (distribution stretch).
        close_floats = [float(c) for c in closes[-w:]]
        cstd = statistics.pstdev(close_floats) if len(close_floats) >= 2 else 0.0
        zscore = (
            (float(price) - (sum(close_floats) / len(close_floats))) / cstd if cstd > 0 else 0.0
        )

        # Recent range box + midpoint.
        rw = cfg.range_window
        range_high = max(highs[-rw:])
        range_low = min(lows[-rw:])
        range_mid = (range_high + range_low) / Decimal("2")

        # Trend strength (same definition as the regime detector) + realized vol.
        sma_fast = _mean_dec(closes[-cfg.trend_fast :])
        sma_slow = _mean_dec(closes[-cfg.trend_slow :])
        trend_strength = float((sma_fast - sma_slow) / price) if price else 0.0
        rets = [float(closes[i] / closes[i - 1] - 1) for i in range(1, n) if closes[i - 1] != 0]
        realized_vol = statistics.pstdev(rets[-cfg.vol_window :]) if len(rets) >= 2 else 0.0

        # Current-bar wick geometry (rejection evidence).
        cur = history[-1]
        rng = cur.high - cur.low
        body_low = min(cur.open, cur.close)
        body_high = max(cur.open, cur.close)
        lower_wick_ratio = float((body_low - cur.low) / rng) if rng > 0 else 0.0
        upper_wick_ratio = float((cur.high - body_high) / rng) if rng > 0 else 0.0

        # Volume z-score (optional confirmation; None if degenerate).
        vfloats = [float(v) for v in win_vols]
        vstd = statistics.pstdev(vfloats) if len(vfloats) >= 2 else 0.0
        volume_zscore = (
            (float(vols[-1]) - (sum(vfloats) / len(vfloats))) / vstd if vstd > 0 else None
        )

        return {
            "atr": _f(atr),
            "vwap": _f(vwap),
            "vwap_available": vwap_available,
            "deviation": _f(deviation),
            "deviation_atr": deviation_atr,
            "zscore": zscore,
            "range_high": _f(range_high),
            "range_low": _f(range_low),
            "range_mid": _f(range_mid),
            "trend_strength": trend_strength,
            "realized_vol": realized_vol,
            "lower_wick_ratio": lower_wick_ratio,
            "upper_wick_ratio": upper_wick_ratio,
            "volume_zscore": volume_zscore,
            "spread_bps": _f(cfg.spread_bps),
            "session_hour": float(history[-1].open_time.hour),
        }
