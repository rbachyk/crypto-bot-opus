"""CompressionBreakoutRanked - compression then directional expansion (CLAUDE.md §13.2).

Only in ``breakout_expansion``. The setup is a prior compression (range percentile <= 0.30) broken
by a strong-bodied bar that closes near its extreme in the breakout direction, with supporting
volume. ``setup_quality`` is the fixed CLAUDE.md blend of regime confidence, compression quality,
breakout body quality, close-location quality, volume rank, and RR quality.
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
_RANGE_PERIOD = 20
_LOOKBACK = 50
_MIN_RR = Decimal("1.8")
_MIN_COST_MULTIPLE = Decimal("3.5")  # §13.2: expected move >= 3.5x round-trip cost
_MAX_COMPRESSION_PCT = Decimal("0.30")
_MIN_BODY = Decimal("0.55")
_MIN_VOLUME_RANK = Decimal("0.55")
_LONG_CLV_MIN = Decimal("0.65")
_SHORT_CLV_MAX = Decimal("0.35")


class CompressionBreakoutRanked:
    name = "compression_breakout_ranked"
    allowed_regimes = frozenset({ProductionRegime.breakout_expansion})

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime != ProductionRegime.breakout_expansion:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")

        is_long = ctx.direction == SignalType.long
        rr = ctx.planned_rr
        prior = ctx.candles[:-1]
        compression_pct = Decimal(str(feat.compression_percentile(prior, _RANGE_PERIOD, _LOOKBACK)))
        body = Decimal(str(feat.body_strength(ctx.candles[-1])))
        clv = Decimal(str(feat.close_location_value(ctx.candles[-1])))

        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if expected_move_cost_multiple(ctx.entry, ctx.target) < _MIN_COST_MULTIPLE:
            return self._reject(ctx, "expected_move_below_cost_multiple")
        if compression_pct > _MAX_COMPRESSION_PCT:
            return self._reject(ctx, "no_prior_compression")
        if body < _MIN_BODY:
            return self._reject(ctx, "weak_breakout_body")
        if ctx.volume_rank < _MIN_VOLUME_RANK:
            return self._reject(ctx, "insufficient_volume")
        if is_long and clv < _LONG_CLV_MIN:
            return self._reject(ctx, "close_not_at_high")
        if not is_long and clv > _SHORT_CLV_MAX:
            return self._reject(ctx, "close_not_at_low")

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
