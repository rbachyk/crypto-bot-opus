"""FailedBreakoutTrap - fade a *failed* range break back to the mean (CLAUDE.md §13.3).

Only in ``range``. A real failed breakout (not a single boundary wick): a bar CLOSES outside an
established range (a genuine breakout), the very next bar fails to follow through and CLOSES back
inside (trapping the breakout traders), with a rejection wick. The fade targets the range midpoint
(a mean-reversion move), with the stop just beyond the failed-break extreme - so this module
OVERRIDES the generic 4R geometry with its own midpoint target / poke stop.

Long fades a failed breakdown (close below the low, then back inside); short fades a failed breakout
(close above the high, then back inside). It is the mirror of a breakout, but its confirmation is
the *failure* rather than the follow-through.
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

_ZERO = Decimal("0")
_ONE = Decimal("1")
_RANGE_AGE_MIN = 24  # §13.3: range age >= 24 closed bars
_MIN_CANDLES = _RANGE_AGE_MIN + 3
_ATR_PERIOD = 14
_MIN_RR = Decimal("1.2")  # §13.3
_MIN_REJECTION_WICK = Decimal("0.35")  # §13.3: rejection wick >= 35% of the candle range
_STOP_BUFFER_ATR = Decimal("0.25")  # stop sits a little beyond the failed-break extreme
_MIN_COST_MULTIPLE = Decimal("3.0")  # the move must clear the cost wall (else it's noise)
# Floor the risk at a real invalidation distance. The poke (failed-break extreme) often sits a
# micro-fraction of an ATR from a close that reclaimed the range, giving risk ~0.3% of price. That
# micro-risk makes R explode (a normal ~1.5% wiggle reads as +5R) AND makes a single bar span BOTH
# the micro-stop and a far target -> the conservative both-touched rule (broker stop-first) scores
# genuine reverts as losses. Pullback/compression both floor at 1 ATR; FBT must too (PSG-9).
_MIN_STOP_ATR = Decimal("1.0")
# §13.3: a failed breakout is a MEAN-REVERSION fade back to the range midpoint (a fixed target),
# held to that target - no trailing (a trail clips the revert), no far runner (the earlier 8R-runner
# read was the micro-risk noise artifact above, not a real edge).
_EXIT_POLICY = None


class FailedBreakoutTrap:
    name = "failed_breakout_trap"
    allowed_regimes = frozenset({ProductionRegime.range})

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime != ProductionRegime.range:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")
        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr <= _ZERO:
            return self._reject(ctx, "insufficient_setup_data")

        is_long = ctx.direction == SignalType.long
        entry = ctx.entry
        # The established range EXCLUDES the breakout bar (-2) and the failure bar (-1).
        window = ctx.candles[-(_RANGE_AGE_MIN + 2):-2]
        range_hi = max(Decimal(str(c.high)) for c in window)
        range_lo = min(Decimal(str(c.low)) for c in window)
        breakout_bar, last = ctx.candles[-2], ctx.candles[-1]

        range_mid = (range_hi + range_lo) / Decimal("2")  # §13.3 fade target (the mean)
        if is_long:
            # Failed breakdown: -2 closed below the range, -1 closed back inside.
            failed = Decimal(str(breakout_bar.close)) < range_lo < Decimal(str(last.close))
            poke = min(Decimal(str(breakout_bar.low)), Decimal(str(last.low)))
            # Invalidation: a new low beyond the failed break, floored at 1 ATR (no micro-stop).
            stop = min(poke - _STOP_BUFFER_ATR * atr, entry - _MIN_STOP_ATR * atr)
            rejection_wick = self._lower_wick_fraction(last)
        else:
            failed = Decimal(str(breakout_bar.close)) > range_hi > Decimal(str(last.close))
            poke = max(Decimal(str(breakout_bar.high)), Decimal(str(last.high)))
            stop = max(poke + _STOP_BUFFER_ATR * atr, entry + _MIN_STOP_ATR * atr)
            rejection_wick = self._upper_wick_fraction(last)

        # OWN geometry: fade back to the range midpoint (mean reversion), held to that fixed target.
        risk = abs(entry - stop)
        target = range_mid
        # The fade only has room if the mean is on the favourable side of the reclaim close.
        room_to_mean = (target - entry) if is_long else (entry - target)
        rr = room_to_mean / risk if risk > _ZERO else _ZERO

        # Hard gates (order gives a specific reason).
        if not failed:
            return self._reject(ctx, "no_failed_breakout")
        if rejection_wick < _MIN_REJECTION_WICK:
            return self._reject(ctx, "weak_rejection_wick")
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(entry, target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")

        range_quality = clamp01(_ONE - Decimal(str(feat.efficiency_ratio(ctx.candles, 14))))
        setup_quality = clamp01(
            Decimal("0.30") * ctx.regime_confidence
            + Decimal("0.25") * range_quality
            + Decimal("0.25") * rejection_wick
            + Decimal("0.20") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=rejection_wick,
            rr_planned=rr,
            entry_planned=entry,
            stop_planned=stop,   # beyond the failed-break extreme, floored at 1 ATR (invalidation)
            tp_planned=target,   # the range midpoint (the mean)
            exit_policy=_EXIT_POLICY,  # mean reversion to a fixed target: HOLD, no trailing
            hard_gate_passed=True,
            rejection_reason=None,
        )

    @staticmethod
    def _lower_wick_fraction(candle: object) -> Decimal:
        hi, lo = Decimal(str(candle.high)), Decimal(str(candle.low))  # type: ignore[attr-defined]
        op, cl = Decimal(str(candle.open)), Decimal(str(candle.close))  # type: ignore[attr-defined]
        rng = hi - lo
        return (min(op, cl) - lo) / rng if rng > _ZERO else _ZERO

    @staticmethod
    def _upper_wick_fraction(candle: object) -> Decimal:
        hi, lo = Decimal(str(candle.high)), Decimal(str(candle.low))  # type: ignore[attr-defined]
        op, cl = Decimal(str(candle.open)), Decimal(str(candle.close))  # type: ignore[attr-defined]
        rng = hi - lo
        return (hi - max(op, cl)) / rng if rng > _ZERO else _ZERO

    def _reject(self, ctx: AlphaContext, reason: str) -> AlphaResult:
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=_ZERO,
            trigger_quality=_ZERO,
            rr_planned=ctx.planned_rr,
            entry_planned=ctx.entry,
            stop_planned=ctx.stop,
            tp_planned=ctx.target,
            hard_gate_passed=False,
            rejection_reason=reason,
        )
