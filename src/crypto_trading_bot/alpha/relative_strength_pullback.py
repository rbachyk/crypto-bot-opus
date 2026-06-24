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
_PULLBACK_LO = Decimal("0.5")  # §13.1: pull-back depth 0.5-1.6 ATR
_PULLBACK_HI = Decimal("1.6")
# §13.1 "no structure break": require intact HH/HL (uptrend) / LH/LL (downtrend) swing structure -
# a real swing analysis, not the old absence-of-a-lower-low proxy.
_MIN_STRUCTURE = Decimal("0.5")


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
        structure = Decimal(str(feat.swing_structure(ctx.candles, _SWING)))
        continuation = self._continuation_trigger(ctx, is_long)

        # Hard gates (order gives a specific reason).
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, ctx.target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")
        if ctx.relative_strength_rank_1h < _RS1H_MIN or ctx.relative_strength_rank_4h < _RS4H_MIN:
            return self._reject(ctx, "weak_relative_strength")
        if not (_PULLBACK_LO <= pullback_atr <= _PULLBACK_HI):
            return self._reject(ctx, "pullback_out_of_band")
        # §13.1: the larger swing structure must still be a trend in our direction.
        bad_struct = structure < _MIN_STRUCTURE if is_long else structure > -_MIN_STRUCTURE
        if bad_struct:
            return self._reject(ctx, "structure_not_intact")
        # §13.1: a real continuation TRIGGER - the bar must resume the trend (close beyond the prior
        # bar's extreme), not merely sit in the pull-back band. A hard gate now, not just a score.
        if not continuation:
            return self._reject(ctx, "no_continuation_trigger")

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
    def _continuation_trigger(ctx: AlphaContext, is_long: bool) -> bool:
        # The trend is resuming: the decision bar closed beyond the PRIOR bar's extreme (a higher
        # high for a long, a lower low for a short) - momentum returning, not still pulling back.
        if len(ctx.candles) < 2:
            return False
        last, prev = ctx.candles[-1], ctx.candles[-2]
        if is_long:
            return float(last.close) > float(prev.high)
        return float(last.close) < float(prev.low)
