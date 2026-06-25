"""CompressionBreakoutRanked - compression then directional expansion (CLAUDE.md §13.2).

The setup is a prior compression (range percentile <= 0.30) broken by a strong-bodied bar that
closes near its extreme in the breakout direction (a close OUTSIDE the 20-bar Donchian), with
supporting volume. ``setup_quality`` is the fixed CLAUDE.md blend of regime confidence, compression
quality, breakout body quality, close-location quality, volume rank, and RR quality.

Regime: ``range`` and ``breakout_expansion``. §13.2 names only ``breakout_expansion``, but a
compression breakout BY NATURE happens while the regime is still ``range`` (the squeeze IS a
low-vol range; the router only flips to ``breakout_expansion`` a bar or two later, by which point
the move is gone - measured: it activated ~never, so the module saw 0 candidates). The module's own
gates (compression percentile + Donchian-close-outside + body + volume + CLV) define the setup
precisely regardless of the regime label, so it is opened to evaluate in ``range`` too. FBT (fade)
and this (follow) are mutually exclusive on any bar - a close is either back inside or outside.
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
from crypto_trading_bot.execution.exit_policy import ExitPolicy
from crypto_trading_bot.regime import features as feat
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_ONE = Decimal("1")
_MIN_CANDLES = 30
_RANGE_PERIOD = 20
_LOOKBACK = 50
_MIN_RR = Decimal("2.0")  # §13.2
_MIN_COST_MULTIPLE = Decimal("3.5")  # §13.2: expected move >= 3.5x round-trip cost
# §13.2 thresholds at the strictest end (compression<=0.25, clv>=0.70, volume top-30%) ALL together
# passed 0 candidates on 30 symbols (PSG-4). The Donchian-close-outside gate is the meaningful
# real-breakout requirement; loosen the rest so the (only consistently positive) module fires again.
_MAX_COMPRESSION_PCT = Decimal("0.30")
_MIN_BODY = Decimal("0.55")
_MIN_VOLUME_RANK = Decimal("0.55")
_LONG_CLV_MIN = Decimal("0.65")
_SHORT_CLV_MAX = Decimal("0.35")
_BREAKOUT_WINDOW = 3  # the Donchian break may have happened within the last few bars (regime lag)
# --- own geometry + trade management (breakout: let winners RUN) ----------------------------------
_ATR_PERIOD = 14
_STOP_BUFFER_ATR = Decimal("0.25")
_MIN_STOP_ATR = Decimal("1.0")  # floor the risk so cost is never a large fraction of R
_RR_CAP = Decimal("12.0")  # far cap; the trail manages the exit (these breakouts run - MFE ~6R)
# Exit tuned (PSG-16): breakouts reach a mean MFE of ~6R, so DON'T choke them. No early breakeven
# (it scratches would-be runners that retest first) and trail only AFTER +4R, 4R behind the peak:
# the initial thrust runs unmanaged, then a wide trail locks the runner. Measured +0.70 R vs the old
# trail(BE1,2,2)/cap5R's +0.12; beat every ATR-based trail (a fixed-R trail locks gains as vol
# expands, an ATR trail loosens and gives more back). A far 12R cap backstops the rare monster move.
_EXIT_POLICY = ExitPolicy(trail_trigger_r=Decimal("4"), trail_distance_r=Decimal("4"))


class CompressionBreakoutRanked:
    name = "compression_breakout_ranked"
    allowed_regimes = frozenset(
        {ProductionRegime.breakout_expansion, ProductionRegime.range}
    )

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime not in self.allowed_regimes:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")

        is_long = ctx.direction == SignalType.long
        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr < ctx.entry * MIN_ATR_FRACTION:
            return self._reject(ctx, "insufficient_volatility")
        # Compression must be measured BEFORE the breakout window: the regime confirms a bar or two
        # AFTER the break, so candles up to -1 are already EXPANDED (range inflated -> percentile
        # reads high -> every real breakout rejected as "no_prior_compression"). End the window at
        # -_BREAKOUT_WINDOW, matching the Donchian gate, so it reflects the genuine pre-break state.
        pre_breakout = ctx.candles[:-_BREAKOUT_WINDOW]
        compression_pct = Decimal(
            str(feat.compression_percentile(pre_breakout, _RANGE_PERIOD, _LOOKBACK))
        )
        body = Decimal(str(feat.body_strength(ctx.candles[-1])))
        clv = Decimal(str(feat.close_location_value(ctx.candles[-1])))
        # §13.2: price must have CLOSED outside the 20-bar Donchian channel (a real breakout, not a
        # strong bar still inside the range). The regime confirms a bar or two AFTER the breakout,
        # so allow the break within the last _BREAKOUT_WINDOW bars (channel taken from BEFORE that
        # window), not only the current bar - else the lag rejects every real breakout.
        prior_channel = ctx.candles[-(_RANGE_PERIOD + _BREAKOUT_WINDOW):-_BREAKOUT_WINDOW]
        donchian_hi, donchian_lo = feat.donchian(prior_channel, _RANGE_PERIOD)
        recent_closes = [float(c.close) for c in ctx.candles[-_BREAKOUT_WINDOW:]]
        broke_out = (
            max(recent_closes) > donchian_hi if is_long else min(recent_closes) < donchian_lo
        )

        # Entry hard gates (geometry/RR checked after, against this module's own target).
        if compression_pct > _MAX_COMPRESSION_PCT:
            return self._reject(ctx, "no_prior_compression")
        if not broke_out:
            return self._reject(ctx, "close_inside_donchian")
        if body < _MIN_BODY:
            return self._reject(ctx, "weak_breakout_body")
        if ctx.volume_rank < _MIN_VOLUME_RANK:
            return self._reject(ctx, "insufficient_volume")
        if is_long and clv < _LONG_CLV_MIN:
            return self._reject(ctx, "close_not_at_high")
        if not is_long and clv > _SHORT_CLV_MAX:
            return self._reject(ctx, "close_not_at_low")

        # OWN geometry: stop just back inside the broken channel (floored at 1 ATR), far runner
        # target, trailing. A return into the channel invalidates the breakout.
        stop, target, risk = self._geometry(ctx, atr, is_long, donchian_hi, donchian_lo)
        rr = abs(target - ctx.entry) / risk if risk > 0 else Decimal("0")
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")

        compression_quality = clamp01(_ONE - compression_pct / _MAX_COMPRESSION_PCT)
        close_location_quality = clv if is_long else _ONE - clv
        setup_quality = clamp01(
            Decimal("0.25") * ctx.regime_confidence
            + Decimal("0.20") * compression_quality
            + Decimal("0.20") * body
            + Decimal("0.15") * close_location_quality
            + Decimal("0.10") * ctx.volume_rank
            + Decimal("0.10") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=close_location_quality,
            rr_planned=rr,
            entry_planned=ctx.entry,
            stop_planned=stop,
            tp_planned=target,
            exit_policy=_EXIT_POLICY,  # breakout: trail, don't cap early
            hard_gate_passed=True,
            rejection_reason=None,
        )

    @staticmethod
    def _geometry(
        ctx: AlphaContext, atr: Decimal, is_long: bool, donchian_hi: float, donchian_lo: float
    ) -> tuple[Decimal, Decimal, Decimal]:
        """(stop, target, risk): stop just back inside the broken channel (floored at 1 ATR).

        A return into the channel invalidates the breakout, so the stop sits at the broken Donchian
        boundary minus a buffer; floored at ``_MIN_STOP_ATR`` ATR so cost stays small. Far runner
        target (``_RR_CAP``); the trailing exit policy manages the actual exit.
        """
        entry = ctx.entry
        buffer = atr * _STOP_BUFFER_ATR
        floor = atr * _MIN_STOP_ATR
        if is_long:
            stop = min(Decimal(str(donchian_hi)) - buffer, entry - floor)
            risk = entry - stop
            return stop, entry + _RR_CAP * risk, risk
        stop = max(Decimal(str(donchian_lo)) + buffer, entry + floor)
        risk = stop - entry
        return stop, entry - _RR_CAP * risk, risk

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
