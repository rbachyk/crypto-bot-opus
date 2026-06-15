"""VolatilityExpansionBreakoutStrategy v1 (Phase 12).

The first *serious* algorithmic candidate for the Opus implementation. It is **not** a
naive high/low breakout — it is a measurable, execution-aware setup with the structure:

    compression  ->  expansion  ->  directional confirmation  ->  execution/cost filter

and only then a trade proposal. Every gate is explicit, deterministic, uses only
past/current candles (no look-ahead), and emits **reason codes** + a **feature
snapshot** for both entry and no-trade outcomes. The strategy *proposes* — it never
sizes risk, places orders, or contacts an exchange; the deterministic risk engine
remains the final authority.

**Disabled for demo/live by default** (`enabled_for_live = False`) until the validation
gates in ``docs/validation_gates.md`` pass.

Regime eligibility (Phase 11 detector, classified on the same history slice):

* allowed:  ``volatility_expansion`` (either side), ``trend_up`` (long only),
  ``trend_down`` (short only).
* blocked:  ``range``, ``volatility_compression`` (watchlist only — never enter),
  and every ``*_no_trade`` / ``no_trade`` regime.

Known limitations (documented, **planned**): single-timeframe input only — the
"15m/1h directional slope" is approximated by a long-lookback slope on the *same*
series; true higher-timeframe data, live spread bps, order-book/liquidity depth, and a
funding estimate are not yet wired in. Cost assumptions are conservative config values,
not live microstructure. Thresholds are round, documented defaults — **not** tuned on a
sample; positive backtests do **not** prove edge.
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

# Regimes in which an entry is permitted, keyed by candidate side.
_ALLOWED_REGIMES_LONG = frozenset({"volatility_expansion", "trend_up"})
_ALLOWED_REGIMES_SHORT = frozenset({"volatility_expansion", "trend_down"})


@dataclass(frozen=True)
class VolatilityBreakoutConfig:
    """Conservative, documented defaults — **not** optimized on any sample."""

    # --- windows (bars) ----------------------------------------------------
    breakout_window: int = 20  # consolidation "box" + N-period high/low break
    atr_period: int = 14
    vol_window: int = 20  # realized-vol window (recent vs prior)
    htf_window: int = 40  # long-lookback slope (proxy for 15m/1h direction)
    # --- compression -------------------------------------------------------
    compression_ratio_max: float = 0.85  # box ATR / prior-baseline ATR <= this
    compression_box_max_pct: float = 0.03  # box high-low span / price <= this
    # --- expansion ---------------------------------------------------------
    expansion_atr_mult: float = 1.5  # breakout bar true-range >= this * box ATR
    expansion_vol_ratio_min: float = 1.15  # recent realized vol / prior >= this
    # --- directional confirmation -----------------------------------------
    body_strength_min: float = 0.5  # |close-open| / (high-low) >= this
    close_location_min: float = 0.6  # close in top/bottom fraction of the bar
    # --- stop / target -----------------------------------------------------
    # Volatility-scaled: risk = stop_atr_mult * ATR; target = target_rr * risk. An
    # ATR-based stop on a fresh expansion sits a volatility-appropriate distance from
    # entry (chasing the box edge gives an absurd RR), and a fixed planned RR keeps the
    # reward honest. Stop distance is bounded so fees can't dominate / risk can't blow up.
    stop_atr_mult: Decimal = Decimal("1.0")
    target_rr: Decimal = Decimal("2.0")
    min_stop_pct: Decimal = Decimal("0.002")  # reject tighter (fees dominate)
    max_stop_pct: Decimal = Decimal("0.05")  # reject wider (risk too large)
    # --- execution / cost filter (conservative config assumptions) ---------
    taker_fee_bps: Decimal = Decimal("5.5")
    spread_bps: Decimal = Decimal("2")  # FULL bid/ask spread
    slippage_bps: Decimal = Decimal("2")
    max_spread_bps: Decimal = Decimal("8")
    min_expected_move_pct: Decimal = Decimal("0.003")
    cost_buffer_mult: Decimal = Decimal("2.0")  # expected move >= this * round-trip cost
    # --- sides -------------------------------------------------------------
    allow_long: bool = True
    allow_short: bool = True

    @property
    def round_trip_cost_rate(self) -> Decimal:
        """Round-trip (entry+exit) adverse cost as a fraction of price."""
        half_spread = (self.spread_bps / Decimal("2")) / _BPS
        per_side = (self.taker_fee_bps / _BPS) + half_spread + (self.slippage_bps / _BPS)
        return per_side * Decimal("2")

    @property
    def min_bars(self) -> int:
        regime_min = RegimeConfig().min_bars
        return (
            max(
                2 * self.breakout_window + 2,  # box + prior baseline (+TR lookback)
                self.atr_period + 1,
                2 * self.vol_window + 1,  # recent + prior vol windows
                self.htf_window + 1,
                regime_min,
            )
            + 1
        )


def _f(value: Decimal) -> float:
    return float(value)


class VolatilityExpansionBreakoutStrategy(Strategy):
    name = "vol_expansion_breakout"
    version = "0.1.0"
    enabled_for_live = False  # gated until validation passes

    def __init__(
        self,
        config: VolatilityBreakoutConfig | None = None,
        *,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        self.config = config or VolatilityBreakoutConfig()
        # The strategy classifies regime itself (deterministic, same history slice) so
        # eligibility is self-contained. Defaults to a fresh Phase 11 detector.
        self.regime_detector = regime_detector or RegimeDetector()

    # --------------------------------------------------------------- params
    def params(self) -> dict[str, str]:
        c = self.config
        return {
            "breakout_window": str(c.breakout_window),
            "atr_period": str(c.atr_period),
            "vol_window": str(c.vol_window),
            "htf_window": str(c.htf_window),
            "compression_ratio_max": str(c.compression_ratio_max),
            "compression_box_max_pct": str(c.compression_box_max_pct),
            "expansion_atr_mult": str(c.expansion_atr_mult),
            "expansion_vol_ratio_min": str(c.expansion_vol_ratio_min),
            "body_strength_min": str(c.body_strength_min),
            "close_location_min": str(c.close_location_min),
            "stop_atr_mult": str(c.stop_atr_mult),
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
        regime = self.regime_detector.classify(history).regime.value
        feats_with_regime = dict(feats)

        # 1) Compression must precede a breakout.
        compressed = (
            (feats["compression_ratio"] or 1.0) <= cfg.compression_ratio_max
            and (feats["box_range_pct"] or 1.0) <= cfg.compression_box_max_pct
        )
        if not compressed:
            return no_trade(
                ["no_compression"], features=feats_with_regime, regime=regime
            )

        # 2) Directional close-break of the consolidation box (no wick-only entries).
        direction = int(feats["breakout_dir"] or 0)
        if direction == 0:
            return no_trade(["no_breakout"], features=feats_with_regime, regime=regime)
        side = SignalType.long if direction > 0 else SignalType.short

        # 3) Side enabled?
        if side is SignalType.long and not cfg.allow_long:
            return no_trade(["long_disabled"], features=feats_with_regime, regime=regime)
        if side is SignalType.short and not cfg.allow_short:
            return no_trade(["short_disabled"], features=feats_with_regime, regime=regime)

        # 4) Regime eligibility (no-trade regimes block entries).
        allowed = _ALLOWED_REGIMES_LONG if side is SignalType.long else _ALLOWED_REGIMES_SHORT
        if regime not in allowed:
            return no_trade(["blocked_regime"], features=feats_with_regime, regime=regime)

        # 5) Expansion trigger: a strong breakout bar AND expanding realized vol.
        strong_bar = (feats["expansion_tr_ratio"] or 0.0) >= cfg.expansion_atr_mult
        vol_expanding = (feats["vol_expansion_ratio"] or 0.0) >= cfg.expansion_vol_ratio_min
        if not (strong_bar and vol_expanding):
            return no_trade(
                ["insufficient_volatility_expansion"], features=feats_with_regime, regime=regime
            )

        # 6) Directional confirmation: strong body + close near the breakout extreme +
        #    non-conflicting higher-timeframe slope (proxy).
        body_ok = (feats["body_strength"] or 0.0) >= cfg.body_strength_min
        loc_ok = (feats["close_location"] or 0.0) >= cfg.close_location_min
        slope = feats["htf_slope"] or 0.0
        slope_ok = slope >= 0.0 if side is SignalType.long else slope <= 0.0
        if not (body_ok and loc_ok and slope_ok):
            return no_trade(
                ["weak_directional_confirmation"], features=feats_with_regime, regime=regime
            )

        # 7) Explicit, volatility-scaled stop / target (controlled planned RR).
        entry = history[-1].close
        atr = Decimal(str(feats["atr_current"]))
        risk = cfg.stop_atr_mult * atr
        if risk <= 0:
            return no_trade(["stop_distance_invalid"], features=feats_with_regime, regime=regime)
        stop_pct = risk / entry
        if stop_pct < cfg.min_stop_pct or stop_pct > cfg.max_stop_pct:
            return no_trade(["stop_distance_invalid"], features=feats_with_regime, regime=regime)
        reward = cfg.target_rr * risk
        if side is SignalType.long:
            stop = entry - risk
            target = entry + reward
        else:
            stop = entry + risk
            target = entry - reward

        # 8) Execution / cost filter.
        if cfg.spread_bps > cfg.max_spread_bps:
            return no_trade(["spread_too_high"], features=feats_with_regime, regime=regime)
        expected_move = abs(target - entry) / entry
        if expected_move < cfg.min_expected_move_pct:
            return no_trade(["expected_move_too_small"], features=feats_with_regime, regime=regime)
        if expected_move < cfg.round_trip_cost_rate * cfg.cost_buffer_mult:
            return no_trade(["cost_buffer_not_met"], features=feats_with_regime, regime=regime)

        planned_rr = abs(target - entry) / risk
        snapshot = dict(feats_with_regime)
        snapshot["expected_move_pct"] = _f(expected_move)
        snapshot["round_trip_cost_pct"] = _f(cfg.round_trip_cost_rate)
        snapshot["planned_rr"] = _f(planned_rr)
        snapshot["stop_pct"] = _f(stop_pct)
        return Signal(
            type=side,
            stop_loss=stop,
            take_profit=target,
            rationale=f"{regime} volatility-expansion breakout ({side.value})",
            reason_codes=(
                "compression_confirmed",
                "expansion_confirmed",
                "direction_confirmed",
                "cost_buffer_met",
            ),
            features=snapshot,
            regime=regime,
            expected_move=expected_move,
            planned_rr=planned_rr,
        )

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

        # True ranges aligned to bar index (trs[i] for i>=1).
        trs: list[Decimal] = [Decimal("0")]
        for i in range(1, n):
            tr = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
            trs.append(tr)

        def mean_dec(values: Sequence[Decimal]) -> Decimal:
            return sum(values, Decimal("0")) / Decimal(len(values)) if values else Decimal("0")

        atr_current = mean_dec(trs[-cfg.atr_period :])

        # Consolidation box = the breakout_window bars BEFORE the current (signal) bar.
        b = cfg.breakout_window
        box = history[-(b + 1) : -1]
        box_high = max(k.high for k in box)
        box_low = min(k.low for k in box)
        box_range = box_high - box_low
        box_range_pct = (box_range / price) if price else Decimal("0")

        # ATR over the box vs the baseline window immediately before it (contraction).
        box_trs = trs[-(b + 1) : -1]
        baseline_trs = trs[-(2 * b + 1) : -(b + 1)]
        atr_box = mean_dec(box_trs)
        atr_baseline = mean_dec(baseline_trs)
        compression_ratio = float(atr_box / atr_baseline) if atr_baseline > 0 else 1.0

        # Realized vol: recent window vs the prior window (expansion ratio).
        rets = [
            float(closes[i] / closes[i - 1] - 1) for i in range(1, n) if closes[i - 1] != 0
        ]
        v = cfg.vol_window
        recent_rets = rets[-v:]
        prior_rets = rets[-2 * v : -v]
        vol_recent = statistics.pstdev(recent_rets) if len(recent_rets) >= 2 else 0.0
        vol_prior = statistics.pstdev(prior_rets) if len(prior_rets) >= 2 else 0.0
        vol_expansion_ratio = (vol_recent / vol_prior) if vol_prior > 0 else 0.0

        # Current (breakout) bar geometry.
        cur_high, cur_low, cur_open, cur_close = highs[-1], lows[-1], opens[-1], closes[-1]
        cur_range = cur_high - cur_low
        cur_tr = trs[-1]
        expansion_tr_ratio = float(cur_tr / atr_box) if atr_box > 0 else 0.0
        body = abs(cur_close - cur_open)
        body_strength = float(body / cur_range) if cur_range > 0 else 0.0

        # Breakout direction by CLOSE (not wick).
        if cur_close > box_high:
            direction = 1
            close_location = float((cur_close - cur_low) / cur_range) if cur_range > 0 else 0.0
        elif cur_close < box_low:
            direction = -1
            close_location = float((cur_high - cur_close) / cur_range) if cur_range > 0 else 0.0
        else:
            direction = 0
            close_location = float((cur_close - cur_low) / cur_range) if cur_range > 0 else 0.0

        # Higher-timeframe slope proxy: SMA(htf_window) now vs one bar earlier.
        h = cfg.htf_window
        sma_now = mean_dec(closes[-h:])
        sma_prev = mean_dec(closes[-(h + 1) : -1])
        htf_slope = float((sma_now - sma_prev) / price) if price else 0.0

        # Volume z-score (optional confirmation; None when volume is flat/degenerate).
        vol_win = vols[-v:]
        vstd = statistics.pstdev(vol_win) if len(vol_win) >= 2 else 0.0
        volume_zscore = (
            (vols[-1] - (sum(vol_win) / len(vol_win))) / vstd if vstd > 0 else None
        )

        return {
            "box_high": _f(box_high),
            "box_low": _f(box_low),
            "box_range_pct": _f(box_range_pct),
            "atr_current": _f(atr_current),
            "atr_box": _f(atr_box),
            "atr_baseline": _f(atr_baseline),
            "compression_ratio": compression_ratio,
            "vol_recent": vol_recent,
            "vol_prior": vol_prior,
            "vol_expansion_ratio": vol_expansion_ratio,
            "current_tr": _f(cur_tr),
            "expansion_tr_ratio": expansion_tr_ratio,
            "body_strength": body_strength,
            "close_location": close_location,
            "breakout_dir": float(direction),
            "htf_slope": htf_slope,
            "volume_zscore": volume_zscore,
            "spread_bps": _f(cfg.spread_bps),
            "session_hour": float(history[-1].open_time.hour),
        }
