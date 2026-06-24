"""FailedBreakoutTrap - fade a failed range break back toward the mean (CLAUDE.md §13.3).

Only in ``range``. The setup is a poke outside the established range that fails (no follow-through)
and closes back inside, trapping breakout traders. Long fades a failed breakdown (poke below the
range low, reclaim); short fades a failed breakout (poke above the range high, rejection).
``setup_quality`` is the fixed CLAUDE.md blend of regime confidence, range quality, failure-speed
quality, reclaim strength, and RR quality. No averaging-down: a single hard stop is assumed.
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
_MIN_CANDLES = 14
_RANGE_AGE_MIN = 12
_MIN_RR = Decimal("1.5")
_MIN_RECLAIM = Decimal("0.55")
# §13.3 gives no explicit cost multiple, but tiny mean-reversion targets are the worst cost-wall
# offenders (research run f7c242: this module was 99.9% of candidates, avg -0.78R, driven almost
# entirely by sub-0.1%-stop trades). Require the same 3.0x floor as the trend module.
_MIN_COST_MULTIPLE = Decimal("3.0")


class FailedBreakoutTrap:
    name = "failed_breakout_trap"
    allowed_regimes = frozenset({ProductionRegime.range})

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime != ProductionRegime.range:
            return None
        if len(ctx.candles) < _MIN_CANDLES + 1:
            return self._reject(ctx, "insufficient_setup_data")

        is_long = ctx.direction == SignalType.long
        rr = ctx.planned_rr
        window = ctx.candles[-(_RANGE_AGE_MIN + 1):-1]
        range_hi = max(float(c.high) for c in window)
        range_lo = min(float(c.low) for c in window)
        last = ctx.candles[-1]
        lo, hi, close = float(last.low), float(last.high), float(last.close)

        if is_long:
            poked = lo < range_lo and close > range_lo  # broke below, closed back inside
        else:
            poked = hi > range_hi and close < range_hi  # broke above, closed back inside

        reclaim = Decimal(str(feat.close_location_value(last)))
        reclaim_strength = reclaim if is_long else _ONE - reclaim

        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, ctx.target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")
        if not poked:
            return self._reject(ctx, "no_failed_breakout")
        if reclaim_strength < _MIN_RECLAIM:
            return self._reject(ctx, "weak_reclaim")

        range_quality = clamp01(_ONE - Decimal(str(feat.efficiency_ratio(ctx.candles, 14))))
        failure_speed_quality = Decimal(str(feat.body_strength(last)))
        setup_quality = clamp01(
            Decimal("0.25") * ctx.regime_confidence
            + Decimal("0.20") * range_quality
            + Decimal("0.20") * failure_speed_quality
            + Decimal("0.20") * reclaim_strength
            + Decimal("0.15") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=reclaim_strength,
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
