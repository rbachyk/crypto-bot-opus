"""RelativeStrengthPullback - pull-back continuation in a confirmed trend (CLAUDE.md §13.1).

Long only in ``trend_up`` (leaders), short only in ``trend_down`` (laggards). The setup is NOT "a
bar poked above the prior bar in an up-regime" - that fires on point B of an A-B-C-D pull-back and
loses. Instead it encodes a real trend-continuation sequence (deterministic, no-lookahead):

1. confirmed swing structure - rising pivot highs AND rising pivot lows (long), via fractal pivots;
2. a Break of Structure - price took out the prior pivot high (the trend is actively continuing);
3. a measured pull-back off that post-BOS swing high (0.5-1.6 ATR) that holds a higher low above the
   last pivot low (structure intact - we did not just break down);
4. pull-back COMPLETION confirmed by >= 2 of N confluences (a micro break of structure up, a strong
   close, momentum, fast-mean reclaim) - not a single engulfing bar.

Short is the exact mirror (LH+LL, BOS down, bounce making a lower high, micro-BOS down). Geometry is
this module's own: protective stop beyond the pull-back swing (floored 1 ATR), a far runner target,
and a trailing exit policy so a real continuation runs and a failed one is cut.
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

_ZERO = Decimal("0")
_ONE = Decimal("1")
_ATR_PERIOD = 14
_MIN_RR = Decimal("1.8")
_MIN_COST_MULTIPLE = Decimal("3.0")  # §13.1: expected move >= 3.0x round-trip cost
_RS1H_MIN = Decimal("0.65")
_RS4H_MIN = Decimal("0.55")
# PSG-7: only trade WITH the symbol's OWN higher-timeframe trend (long when its 15m+1h trend is up,
# short when down). A clear lean is required; |htf_trend_dir| below this is "undecided" (a
# directionless / range symbol) -> no trade, since range has its own strategies (FBT/compression).
_HTF_DEADZONE = Decimal("0.33")
_PULLBACK_LO = Decimal("0.5")  # §13.1: pull-back depth 0.5-1.6 ATR (off the post-BOS swing extreme)
_PULLBACK_HI = Decimal("1.6")
# --- structure analysis (fractal swing pivots over a bounded recent window) -----------------------
_STRUCT_LOOKBACK = 90  # bars of history scanned for swing pivots (keeps the pivot scan O(window))
_PIVOT_LEFT = 3
_PIVOT_RIGHT = 3
_MIN_STRUCT_BARS = 2 * (_PIVOT_LEFT + _PIVOT_RIGHT) + 6  # enough to confirm >= 2 pivots a side
_FAST_EMA = 9  # the fast mean a pull-back dips below and a resumption reclaims
_MICRO_SWING = 3  # local pull-back bars defining the minor swing the resumption must break
_MIN_CONFLUENCES = 2  # pull-back completion needs >= 2 of N confluences (flexible; harden later)
# --- own geometry + trade management (trend continuation: let winners RUN) ------------------------
_STOP_BUFFER_ATR = Decimal("0.25")
_MIN_STOP_ATR = Decimal("1.0")  # floor the risk so cost is never a large fraction of R
_RR_CAP = Decimal("12.0")  # far cap; the trail manages the exit (gated pull-backs run - MFE ~4.4R)
# Exit tuned (PSG-17) on the PSG-7-gated candidates: their raw held edge is ~+0.45 R but the old
# breakeven@1R + 2R-trail clipped it to ~0. No early breakeven, trail only after +3R, 4R behind the
# peak, cap 12R -> +0.17 R (the best trailing exit; matches compression's let-it-run family). The
# aggressive no-trail hold scores +0.45 but at 20% win - too variant for the risk limits.
_EXIT_POLICY = ExitPolicy(trail_trigger_r=Decimal("3"), trail_distance_r=Decimal("4"))


class RelativeStrengthPullback:
    name = "relative_strength_pullback"
    # Also `range`: the regime router is heavily range-biased (it only calls `trend` on a ~5-ATR
    # displacement, so a normal up/down-drift is labelled `range` - trend regimes are active on only
    # ~0.5% of bars, starving this module). The module's OWN structure gates (confirmed rising HH+HL
    # / falling LH+LL pivots + a higher/lower low holding) define the trend regardless of the regime
    # label - a true range has no such structure and self-rejects. (Deliberate §13.1 extension.)
    allowed_regimes = frozenset(
        {ProductionRegime.trend_up, ProductionRegime.trend_down, ProductionRegime.range}
    )

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        is_long = ctx.direction == SignalType.long
        # A long pull-back only in an up-trend OR a (possibly mislabelled) range; short the mirror.
        long_ok = {ProductionRegime.trend_up, ProductionRegime.range}
        short_ok = {ProductionRegime.trend_down, ProductionRegime.range}
        if ctx.active_regime not in (long_ok if is_long else short_ok):
            return None
        if len(ctx.candles) < _MIN_STRUCT_BARS:
            return self._reject(ctx, "insufficient_setup_data")
        atr = Decimal(str(feat.atr(ctx.candles, _ATR_PERIOD)))
        if atr < ctx.entry * MIN_ATR_FRACTION:
            return self._reject(ctx, "insufficient_volatility")

        # PSG-7 directional gate: trade only WITH the symbol's own HTF trend (skipped if not fed).
        if ctx.htf_trend_dir is not None:
            up = ctx.htf_trend_dir >= _HTF_DEADZONE
            down = ctx.htf_trend_dir <= -_HTF_DEADZONE
            if (is_long and not up) or (not is_long and not down):
                reason = "htf_trend_against" if (up or down) else "htf_trend_undecided"
                return self._reject(ctx, reason)

        # Relative strength is already direction-adjusted upstream (leaders for long, laggards for
        # short), so the same threshold applies to both sides.
        if ctx.relative_strength_rank_1h < _RS1H_MIN or ctx.relative_strength_rank_4h < _RS4H_MIN:
            return self._reject(ctx, "weak_relative_strength")

        setup = self._trend_pullback(ctx, atr, is_long)
        if isinstance(setup, str):
            return self._reject(ctx, setup)
        swing_extreme, pullback_depth, reclaim, confluences = setup

        # OWN geometry: protective stop beyond the pull-back swing, far runner target, trailing.
        stop, target, risk = self._geometry(ctx, atr, is_long, swing_extreme)
        rr = abs(target - ctx.entry) / risk if risk > _ZERO else _ZERO
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")

        pullback_q = clamp01(_ONE - abs(pullback_depth - _ONE) / _ONE)  # peak at ~1.0 ATR
        confluence_q = clamp01(Decimal(confluences) / Decimal("4"))
        setup_quality = clamp01(
            Decimal("0.22") * ctx.regime_confidence
            + Decimal("0.18") * ctx.relative_strength_rank_1h
            + Decimal("0.12") * ctx.relative_strength_rank_4h
            + Decimal("0.18") * pullback_q
            + Decimal("0.20") * confluence_q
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

    def _trend_pullback(
        self, ctx: AlphaContext, atr: Decimal, is_long: bool
    ) -> tuple[Decimal, Decimal, Decimal, int] | str:
        """The §13.1 sequence: ``(swing_extreme, pullback_depth_atr, reclaim_q, confluences)`` or a
        rejection-reason string.

        Rising confirmed pivot highs AND lows ARE the break of structure (the last swing took out
        the prior swing high). We require the most recent confirmed pivot to be the swing HIGH (a
        long), so we are in the pull-back leg off it, then check the pull-back is measured, holds a
        higher low above the prior pivot low, and is COMPLETING (>= 2 confluences). The returned
        ``swing_extreme`` is the pull-back's protective extreme (its low for a long; stop past it).
        """
        window = list(ctx.candles)[-_STRUCT_LOOKBACK:]
        pivot_hi, pivot_lo = feat.swing_pivots(window, left=_PIVOT_LEFT, right=_PIVOT_RIGHT)
        if len(pivot_hi) < 2 or len(pivot_lo) < 2:
            return "no_confirmed_swings"
        entry = ctx.entry
        (hi_idx, hi_px), (lo_idx, lo_px) = pivot_hi[-1], pivot_lo[-1]

        if is_long:
            # HH + HL = break of structure up; the most recent pivot must be the swing high so we
            # are in the pull-back off it (not already past a confirmed pull-back low).
            if not (pivot_hi[-1][1] > pivot_hi[-2][1] and pivot_lo[-1][1] > pivot_lo[-2][1]):
                return "structure_not_trending"
            if hi_idx <= lo_idx:
                return "no_pullback_yet"
            pull = window[hi_idx + 1:]
            depth = (Decimal(str(hi_px)) - entry) / atr
            if not (_PULLBACK_LO <= depth <= _PULLBACK_HI):
                return "pullback_out_of_band"
            pull_low = min(float(c.low) for c in pull)
            if Decimal(str(pull_low)) <= Decimal(str(lo_px)):
                return "pullback_broke_structure"  # higher low must hold above the last pivot low
            confluences = self._completion_confluence(window, pull, is_long=True)
            if confluences < _MIN_CONFLUENCES:
                return "pullback_not_confirmed"
            reclaim = Decimal(str(feat.close_location_value(window[-1])))
            return Decimal(str(pull_low)), depth, reclaim, confluences

        if not (pivot_lo[-1][1] < pivot_lo[-2][1] and pivot_hi[-1][1] < pivot_hi[-2][1]):
            return "structure_not_trending"  # not LH + LL
        if lo_idx <= hi_idx:
            return "no_pullback_yet"  # most recent pivot must be the swing low (bounce off it)
        pull = window[lo_idx + 1:]
        depth = (entry - Decimal(str(lo_px))) / atr
        if not (_PULLBACK_LO <= depth <= _PULLBACK_HI):
            return "pullback_out_of_band"
        pull_high = max(float(c.high) for c in pull)
        if Decimal(str(pull_high)) >= Decimal(str(hi_px)):
            return "pullback_broke_structure"  # lower high must hold below the last pivot high
        confluences = self._completion_confluence(window, pull, is_long=False)
        if confluences < _MIN_CONFLUENCES:
            return "pullback_not_confirmed"
        reclaim = _ONE - Decimal(str(feat.close_location_value(window[-1])))
        return Decimal(str(pull_high)), depth, reclaim, confluences

    @staticmethod
    def _completion_confluence(window: list, pull: list, *, is_long: bool) -> int:
        """Count pull-back COMPLETION confluences on the decision bar (>= 2 confirms resumption).

        N = 4: a micro break of structure (close beyond the LOCAL minor swing - the last few
        pull-back bars, the C->D turn, not just the prior bar and not the whole pull-back's extreme
        which sits under the swing high), a strong close, a momentum bar, and a fast-mean reclaim.
        """
        last = window[-1]
        prev = window[-2]
        cls, opn = float(last.close), float(last.open)
        clv = feat.close_location_value(last)
        ema_fast = feat.ema([float(c.close) for c in window], _FAST_EMA)
        local = pull[:-1][-_MICRO_SWING:]  # the recent pull-back bars before the decision bar
        if is_long:
            micro_bos = bool(local) and cls > max(float(c.high) for c in local)
            strong_close = clv >= 0.60
            momentum = cls > opn and cls > float(prev.close)
            reclaim_mean = cls > ema_fast
        else:
            micro_bos = bool(local) and cls < min(float(c.low) for c in local)
            strong_close = clv <= 0.40
            momentum = cls < opn and cls < float(prev.close)
            reclaim_mean = cls < ema_fast
        return int(micro_bos) + int(strong_close) + int(momentum) + int(reclaim_mean)

    @staticmethod
    def _geometry(
        ctx: AlphaContext, atr: Decimal, is_long: bool, swing_extreme: Decimal
    ) -> tuple[Decimal, Decimal, Decimal]:
        """(stop, target, risk): stop beyond the pull-back swing extreme (floored 1 ATR), runner tp.

        A break of the pull-back swing (its low for a long) invalidates the continuation; the stop
        sits just past it, but no closer than ``_MIN_STOP_ATR`` ATR so cost stays a small fraction
        of R. The target is a far ``_RR_CAP``; the trailing exit policy manages the real exit.
        """
        entry = ctx.entry
        buffer = atr * _STOP_BUFFER_ATR
        floor = atr * _MIN_STOP_ATR
        if is_long:
            stop = min(swing_extreme - buffer, entry - floor)
            risk = entry - stop
            return stop, entry + _RR_CAP * risk, risk
        stop = max(swing_extreme + buffer, entry + floor)
        risk = stop - entry
        return stop, entry - _RR_CAP * risk, risk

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
