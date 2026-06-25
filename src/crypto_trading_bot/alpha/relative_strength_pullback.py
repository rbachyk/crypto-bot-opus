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
from crypto_trading_bot.execution.exit_policy import ExitPolicy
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
# --- own geometry + trade management (trend continuation: let winners RUN) ------------------------
_STOP_SWING = 5  # bars defining the pull-back swing the protective stop sits beyond
_STOP_BUFFER_ATR = Decimal("0.25")
_MIN_STOP_ATR = Decimal("1.0")  # floor the risk so cost is never a large fraction of R
_RR_CAP = Decimal("5.0")  # a far cap; the trailing stop manages the exit before then
# Ride the trend: lock breakeven (fee-adjusted) after +1R, then trail 2R behind the high-water once
# the move has extended +2R, so a real continuation runs and a reversal exits.
_EXIT_POLICY = ExitPolicy(
    breakeven_trigger_r=Decimal("1"), trail_trigger_r=Decimal("2"), trail_distance_r=Decimal("2"),
)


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

        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr <= 0:
            return self._reject(ctx, "insufficient_setup_data")

        pullback_atr = self._pullback_depth_atr(ctx, atr, is_long)
        reclaim = self._reclaim_quality(ctx, is_long)
        structure = Decimal(str(feat.swing_structure(ctx.candles, _SWING)))
        continuation = self._continuation_trigger(ctx, is_long)

        # Entry hard gates (order gives a specific reason).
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

        # OWN geometry: protective stop beyond the pull-back swing, a far runner target, trailing.
        stop, target, risk = self._geometry(ctx, atr, is_long)
        rr = abs(target - ctx.entry) / risk if risk > 0 else Decimal("0")
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")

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
            stop_planned=stop,
            tp_planned=target,
            exit_policy=_EXIT_POLICY,  # trend continuation: trail, don't cap early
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
    def _geometry(
        ctx: AlphaContext, atr: Decimal, is_long: bool
    ) -> tuple[Decimal, Decimal, Decimal]:
        """(stop, target, risk): stop beyond the pull-back swing (floored 1 ATR), far runner target.

        The stop sits just past the recent pull-back extreme - a break there invalidates the
        continuation - but no closer than ``_MIN_STOP_ATR`` ATR so cost stays a small fraction of R.
        The target is a far ``_RR_CAP`` so the trend can run; the trailing exit policy manages it.
        """
        entry = ctx.entry
        window = ctx.candles[-_STOP_SWING:]
        buffer = atr * _STOP_BUFFER_ATR
        floor = atr * _MIN_STOP_ATR
        if is_long:
            swing_low = min(Decimal(str(c.low)) for c in window)
            stop = min(swing_low - buffer, entry - floor)
            risk = entry - stop
            return stop, entry + _RR_CAP * risk, risk
        swing_high = max(Decimal(str(c.high)) for c in window)
        stop = max(swing_high + buffer, entry + floor)
        risk = stop - entry
        return stop, entry - _RR_CAP * risk, risk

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
