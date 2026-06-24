"""FundingOISqueezeContinuation - crowded-funding + rising-OI squeeze fuel (CLAUDE.md §13.4).

EXPERIMENTAL ONLY (Module 4). Trades the continuation of a move when one side of the book is
crowded: an extreme funding rate against the trade direction (shorts paying in a long, longs paying
in a short) plus *rising* open interest means trapped positions that get squeezed, accelerating
the move. It is allowed in ``breakout_expansion``, ``trend_up`` and ``trend_down``.

Per §13.4 this module requires funding AND open-interest features to be present; in production
candle-only generation they are absent (``has_funding``/``has_open_interest`` False), so it always
hard-gate-fails there. It is **not** in ``PRODUCTION_MODULES`` and must not be promoted before the
separate funding/OI walk-forward gate (>= 20,000 candidate rows with funding/OI coverage). Like
every alpha module it only scores and proposes - it never places orders or bypasses risk.
"""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.alpha.base import AlphaContext, AlphaResult, clamp01, rr_quality
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_MIN_CANDLES = 30
_MIN_RR = Decimal("1.8")
_MIN_FUNDING_ZSCORE = Decimal("1.0")  # |funding z-score| must be at least this to count as extreme
_MIN_OI_CHANGE_1H = Decimal("0.0")  # OI must be rising (fresh positions fuelling the squeeze)
_FUNDING_Z_FULL = Decimal("3.0")  # |z| at which funding-extremity quality saturates to 1.0


class FundingOISqueezeContinuation:
    name = "funding_oi_squeeze_continuation"
    allowed_regimes = frozenset({
        ProductionRegime.breakout_expansion,
        ProductionRegime.trend_up,
        ProductionRegime.trend_down,
    })

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime not in self.allowed_regimes:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")

        # §13.4: funding AND OI features must both be present (absent in production -> reject).
        if not ctx.has_funding:
            return self._reject(ctx, "missing_funding_data")
        if not ctx.has_open_interest:
            return self._reject(ctx, "missing_open_interest_data")

        is_long = ctx.direction == SignalType.long
        rr = ctx.planned_rr
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")
        if abs(ctx.funding_zscore_30d) < _MIN_FUNDING_ZSCORE:
            return self._reject(ctx, "funding_not_extreme")
        # Squeeze fuel must oppose the trade: shorts crowded (funding < 0) feed a long; longs
        # crowded (funding > 0) feed a short. The wrong sign is crowding *with* us, not a squeeze.
        if is_long and ctx.funding_sign >= 0:
            return self._reject(ctx, "funding_sign_not_squeeze")
        if not is_long and ctx.funding_sign <= 0:
            return self._reject(ctx, "funding_sign_not_squeeze")
        if ctx.oi_change_1h <= _MIN_OI_CHANGE_1H:
            return self._reject(ctx, "open_interest_not_rising")

        funding_q = clamp01(abs(ctx.funding_zscore_30d) / _FUNDING_Z_FULL)
        oi_q = clamp01(ctx.oi_change_1h / Decimal("0.10"))  # +10% OI/1h saturates the OI quality
        setup_quality = clamp01(
            Decimal("0.30") * ctx.regime_confidence
            + Decimal("0.30") * funding_q
            + Decimal("0.20") * oi_q
            + Decimal("0.20") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=funding_q,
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
