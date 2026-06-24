"""RelativeStrengthPullback - pull-back continuation in a confirmed trend (CLAUDE.md §13.1).

Long only in ``trend_up`` (leaders), short only in ``trend_down`` (laggards). The setup is a
measured pull-back (0.3-1.8 ATR) into a still-intact trend with a reclaim trigger, not a
discretionary EMA bounce. ``setup_quality`` is the fixed CLAUDE.md blend of regime confidence,
relative strength (1h/4h), pull-back depth quality, reclaim quality, and RR quality.
"""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.alpha.base import (
    AlphaContext,
    AlphaResult,
    clamp01,
    expected_move_cost_multiple,
    rr_quality,
)
from crypto_trading_bot.regime import features as feat
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_ONE = Decimal("1")
_MIN_CANDLES = 30
_ATR_PERIOD = 14
_SWING = 20
_MIN_RR = Decimal("1.8")
_MIN_COST_MULTIPLE = Decimal("3.0")  # §13.1: expected move >= 3.0x round-trip cost
_RS1H_MIN = Decimal("0.65")
_RS4H_MIN = Decimal("0.55")
_PULLBACK_LO = Decimal("0.3")
_PULLBACK_HI = Decimal("1.8")


class RelativeStrengthPullback:
    name = "relative_strength_pullback"
    allowed_regimes = frozenset({ProductionRegime.trend_up, ProductionRegime.trend_down})

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        is_long = ctx.direction == SignalType.long
        # Direction must match the trend regime, else this is not our setup.
        if is_long and ctx.active_regime != ProductionRegime.trend_up:
            return None
        if not is_long and ctx.active_regime != ProductionRegime.trend_down:
            return None

        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")

        rr = ctx.planned_rr
        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr <= 0:
            return self._reject(ctx, "insufficient_setup_data")

        pullback_atr = self._pullback_depth_atr(ctx, atr, is_long)
        reclaim = self._reclaim_quality(ctx, is_long)
        structure_broken = self._structure_break(ctx, is_long)

        # Hard gates (order gives a specific reason).
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, ctx.target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")
        if ctx.relative_strength_rank_1h < _RS1H_MIN or ctx.relative_strength_rank_4h < _RS4H_MIN:
            return self._reject(ctx, "weak_relative_strength")
        if not (_PULLBACK_LO <= pullback_atr <= _PULLBACK_HI):
            return self._reject(ctx, "pullback_out_of_band")
        if structure_broken:
            return self._reject(ctx, "structure_break")

        pullback_q = clamp01(_ONE - abs(pullback_atr - _ONE) / _ONE)  # peak at ~1.0 ATR
        setup_quality = clamp01(
            Decimal("0.25") * ctx.regime_confidence
            + Decimal("0.20") * ctx.relative_strength_rank_1h
            + Decimal("0.15") * ctx.relative_strength_rank_4h
            + Decimal("0.20") * pullback_q
            + Decimal("0.10") * reclaim
            + Decimal("0.10") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=reclaim,
            rr_planned=rr,
            entry_planned=ctx.entry,
            stop_planned=ctx.stop,
            tp_planned=ctx.target,
            hard_gate_passed=True,
            rejection_reason=None,
        )

    def _reject(self, ctx: AlphaContext, reason: str) -> AlphaResult:
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=Decimal("0"),
            trigger_quality=Decimal("0"),
            rr_planned=ctx.planned_rr,
            entry_planned=ctx.entry,
            stop_planned=ctx.stop,
            tp_planned=ctx.target,
            hard_gate_passed=False,
            rejection_reason=reason,
        )

    @staticmethod
    def _pullback_depth_atr(ctx: AlphaContext, atr: Decimal, is_long: bool) -> Decimal:
        window = ctx.candles[-_SWING:]
        if is_long:
            swing_high = max(Decimal(str(c.high)) for c in window)
            return (swing_high - ctx.entry) / atr
        swing_low = min(Decimal(str(c.low)) for c in window)
        return (ctx.entry - swing_low) / atr

    @staticmethod
    def _reclaim_quality(ctx: AlphaContext, is_long: bool) -> Decimal:
        clv = Decimal(str(feat.close_location_value(ctx.candles[-1])))
        return clv if is_long else _ONE - clv

    @staticmethod
    def _structure_break(ctx: AlphaContext, is_long: bool) -> bool:
        # Long: recent lows breaking below the prior swing low (HL violated). Short: mirror.
        recent = ctx.candles[-5:]
        prior = ctx.candles[-_SWING:-5]
        if not prior:
            return False
        if is_long:
            return min(float(c.low) for c in recent) < min(float(c.low) for c in prior)
        return max(float(c.high) for c in recent) > max(float(c.high) for c in prior)
