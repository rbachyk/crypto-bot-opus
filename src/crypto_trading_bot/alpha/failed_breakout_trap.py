"""FailedBreakoutTrap - fade a *failed* break of a tested range boundary (CLAUDE.md §13.3).

Only in ``range``. Not "any 24-bar extreme poked and came back" - that fades levels that were never
levels. The setup is structural (same rigour as the pull-back redesign):

1. a TESTED range - boundaries from fractal swing pivots, each touched >= 2 times (a real level, not
   a single spike);
2. a liquidity SWEEP - a recent bar wicks beyond the boundary (taking the stops resting past it);
3. a RECLAIM - the decision bar closes back inside the range;
4. reversal COMPLETION confirmed by >= 2 of N confluences (rejection wick, decisive reclaim,
   momentum, strong close) - not a single bar.

Long fades a swept support (wick below the low, reclaim up); short fades a swept resistance. Target
is the range midpoint (mean reversion), held to that fixed target - no trailing. Stop sits just
beyond the sweep extreme (floored 1 ATR so cost stays a small fraction of R).
"""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.alpha.base import (
    MIN_ATR_FRACTION,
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
_RANGE_LOOKBACK = 60  # bars scanned for the range's swing pivots
_PIVOT_LEFT = 2
_PIVOT_RIGHT = 2
_MIN_CANDLES = _RANGE_LOOKBACK
_ATR_PERIOD = 14
_LEVEL_TOL_ATR = Decimal("0.5")  # pivots within this of the extreme count as TESTING that level
_MIN_TESTS = 2  # the swept boundary must be a real level - touched >= 2 times
_SWEEP_WINDOW = 3  # the wick beyond the boundary happened within the last few bars
_MIN_RR = Decimal("1.2")  # §13.3
_MIN_REJECTION_WICK = Decimal("0.35")  # §13.3 wick (here one of the reversal confluences)
_MIN_REVERSAL_CONFLUENCES = 2  # >= 2 of N confirm the reversal (flexible; harden later)
_MIN_COST_MULTIPLE = Decimal("3.0")  # the move to the mean must clear the cost wall
_STOP_BUFFER_ATR = Decimal("0.25")
_MIN_STOP_ATR = Decimal("1.0")  # floor the risk: no micro-stop (it makes R explode, see PSG-9)
_FAST_EMA = 9
_EXIT_POLICY = None  # mean reversion to a fixed midpoint target: HOLD, no trailing


class FailedBreakoutTrap:
    name = "failed_breakout_trap"
    allowed_regimes = frozenset({ProductionRegime.range})

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime != ProductionRegime.range:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")
        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr < ctx.entry * MIN_ATR_FRACTION:
            return self._reject(ctx, "insufficient_volatility")

        setup = self._sweep_reclaim(ctx, atr, ctx.direction == SignalType.long)
        if isinstance(setup, str):
            return self._reject(ctx, setup)
        stop, target, rejection_wick, confluences, range_quality = setup

        entry = ctx.entry
        risk = abs(entry - stop)
        is_long = ctx.direction == SignalType.long
        room_to_mean = (target - entry) if is_long else (entry - target)
        rr = room_to_mean / risk if risk > _ZERO else _ZERO
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(entry, target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")

        setup_quality = clamp01(
            Decimal("0.30") * ctx.regime_confidence
            + Decimal("0.25") * range_quality
            + Decimal("0.20") * rejection_wick
            + Decimal("0.15") * clamp01(Decimal(confluences) / Decimal("4"))
            + Decimal("0.10") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=rejection_wick,
            rr_planned=rr,
            entry_planned=entry,
            stop_planned=stop,   # just beyond the sweep extreme, floored 1 ATR (invalidation)
            tp_planned=target,   # the range midpoint (the mean)
            exit_policy=_EXIT_POLICY,  # mean reversion to a fixed target: HOLD, no trailing
            hard_gate_passed=True,
            rejection_reason=None,
        )

    def _sweep_reclaim(
        self, ctx: AlphaContext, atr: Decimal, is_long: bool
    ) -> tuple[Decimal, Decimal, Decimal, int, Decimal] | str:
        """Tested-range sweep + reclaim. Returns ``(stop, target, rejection_wick, confluences,
        range_quality)`` or a rejection-reason string."""
        window = list(ctx.candles)[-_RANGE_LOOKBACK:]
        pivot_hi, pivot_lo = feat.swing_pivots(window, left=_PIVOT_LEFT, right=_PIVOT_RIGHT)
        if len(pivot_hi) < 2 or len(pivot_lo) < 2:
            return "no_range_structure"
        range_hi = max(p for _, p in pivot_hi)
        range_lo = min(p for _, p in pivot_lo)
        tol = float(_LEVEL_TOL_ATR * atr)
        range_mid = (Decimal(str(range_hi)) + Decimal(str(range_lo))) / Decimal("2")
        entry = ctx.entry
        recent = window[-_SWEEP_WINDOW:]
        last = window[-1]

        if is_long:
            tests = sum(1 for _, p in pivot_lo if abs(p - range_lo) <= tol)
            poke = min(Decimal(str(c.low)) for c in recent)
            swept = poke < Decimal(str(range_lo))            # wick took liquidity below support
            reclaim = entry > Decimal(str(range_lo))         # decision bar closed back inside
            stop = min(poke - _STOP_BUFFER_ATR * atr, entry - _MIN_STOP_ATR * atr)
            target = range_mid
            rejection_wick = self._lower_wick_fraction(last)
        else:
            tests = sum(1 for _, p in pivot_hi if abs(p - range_hi) <= tol)
            poke = max(Decimal(str(c.high)) for c in recent)
            swept = poke > Decimal(str(range_hi))
            reclaim = entry < Decimal(str(range_hi))
            stop = max(poke + _STOP_BUFFER_ATR * atr, entry + _MIN_STOP_ATR * atr)
            target = range_mid
            rejection_wick = self._upper_wick_fraction(last)

        if tests < _MIN_TESTS:
            return "boundary_not_tested"
        if not (swept and reclaim):
            return "no_sweep_reclaim"
        confluences = self._reversal_confluence(
            window, atr, Decimal(str(range_lo if is_long else range_hi)), rejection_wick, is_long
        )
        if confluences < _MIN_REVERSAL_CONFLUENCES:
            return "reversal_not_confirmed"
        range_quality = clamp01(_ONE - Decimal(str(feat.efficiency_ratio(ctx.candles, 14))))
        return stop, target, rejection_wick, confluences, range_quality

    @staticmethod
    def _reversal_confluence(
        window: list, atr: Decimal, level: Decimal, rejection_wick: Decimal, is_long: bool
    ) -> int:
        """Count reversal confluences on the reclaim bar (>= 2 confirm the failed break).

        N = 4: a rejection wick (§13.3), a DECISIVE reclaim (close clears the swept level by a
        buffer, not a marginal poke-back), a momentum bar, and a strong close location.
        """
        last = window[-1]
        prev = window[-2]
        cls, opn = float(last.close), float(last.open)
        clv = feat.close_location_value(last)
        buf = float(_STOP_BUFFER_ATR * atr)
        wick_ok = rejection_wick >= _MIN_REJECTION_WICK
        if is_long:
            decisive = cls > float(level) + buf
            momentum = cls > opn and cls > float(prev.close)
            strong_close = clv >= 0.60
        else:
            decisive = cls < float(level) - buf
            momentum = cls < opn and cls < float(prev.close)
            strong_close = clv <= 0.40
        return int(wick_ok) + int(decisive) + int(momentum) + int(strong_close)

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
