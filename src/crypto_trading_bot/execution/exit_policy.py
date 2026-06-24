"""Configurable trade-management exit policy: fee-adjusted breakeven + R-trailing stop.

The default simulator exit is a fixed stop + fixed take-profit. That leaves money on the table:
measured on a real candidate dataset, losing trades first reached ~+0.8R favorable and the price of
winners ran to ~+2.3R MFE before giving it all back. This policy adds two managed-stop behaviours
that only ever TIGHTEN the stop, never loosen it:

* **fee-adjusted breakeven** - once price has moved ``breakeven_trigger_r`` in favour, the stop
  moves to a breakeven level that is the entry adjusted by the round-trip cost (entry + cost for a
  long, entry - cost for a short), so a "breakeven" stop-out nets ~0 after fees, not a loss of them;
* **R-trailing** - once price has moved ``trail_trigger_r`` in favour, the stop trails
  ``trail_distance_r`` (in R) below the favourable high-water mark, locking in a runner.

A fixed hard take-profit (the geometry's target) still caps the upside; the trail manages everything
below that cap. To stay no-lookahead the high-water mark used for a bar reflects only PRIOR bars
(the caller updates it AFTER the bar's exit check), so a bar's own favourable wick can never be used
to raise the stop that the same bar's adverse wick then hits.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.execution.models import PositionSide

_ZERO = Decimal("0")
_ONE = Decimal("1")


@dataclass(frozen=True)
class ExitPolicy:
    """Managed-stop parameters. ``None`` triggers disable that behaviour (fixed stop only)."""

    breakeven_trigger_r: Decimal | None = None
    trail_trigger_r: Decimal | None = None
    trail_distance_r: Decimal | None = None
    # Round-trip cost as a fraction of price (entry + exit fees/spread/slippage). The breakeven
    # level is the entry shifted by this, so a breakeven stop covers costs instead of paying them.
    round_trip_cost_rate: Decimal = Decimal("0.0017")

    @property
    def is_active(self) -> bool:
        return self.breakeven_trigger_r is not None or (
            self.trail_trigger_r is not None and self.trail_distance_r is not None
        )

    def managed_stop(
        self,
        *,
        side: PositionSide,
        entry_ref: Decimal,
        risk_per_unit: Decimal,
        original_stop: Decimal,
        high_water: Decimal,
    ) -> Decimal:
        """The tightened stop for this bar given the favourable high-water mark (from PRIOR bars).

        Only ever moves the stop in the protective direction; returns ``original_stop`` until a
        trigger is reached.
        """
        if risk_per_unit <= _ZERO:
            return original_stop
        is_long = side == PositionSide.long
        favorable_r = (
            (high_water - entry_ref) / risk_per_unit
            if is_long
            else (entry_ref - high_water) / risk_per_unit
        )
        stop = original_stop

        if self.breakeven_trigger_r is not None and favorable_r >= self.breakeven_trigger_r:
            shift = entry_ref * self.round_trip_cost_rate
            breakeven = entry_ref + shift if is_long else entry_ref - shift
            stop = max(stop, breakeven) if is_long else min(stop, breakeven)

        if (
            self.trail_trigger_r is not None
            and self.trail_distance_r is not None
            and favorable_r >= self.trail_trigger_r
        ):
            offset = self.trail_distance_r * risk_per_unit
            trail = high_water - offset if is_long else high_water + offset
            stop = max(stop, trail) if is_long else min(stop, trail)

        return stop


#: A disabled policy (fixed stop + target only) - the default, preserving legacy behaviour.
NO_MANAGEMENT = ExitPolicy()
