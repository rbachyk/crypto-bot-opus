"""MarketShockRelativeStrength - relative strength after a market-wide shock (CLAUDE.md §13.5).

EXPERIMENTAL ONLY (Module 5). After BTCUSDT or ETHUSDT moves at least 1.5% over 30 minutes and
universe breadth stabilises for at least 3 closed 5m bars, this module looks for symbols that stood
out against the shock:

* long: the symbol fell *less* than the universe median, reclaimed VWAP, and holds a higher low;
* short: the symbol bounced *less* than the universe median, failed to reclaim VWAP, and made no
  higher low (it stays the relative laggard).

The shock window, breadth stability, return-vs-universe-median, VWAP reclaim and higher-low flags
are decision-time inputs on :class:`AlphaContext` (computed upstream, exactly like the
relative-strength ranks); by default no shock is active so the module stays idle. It is **not** in
``PRODUCTION_MODULES`` and only scores/proposes - it never places orders or bypasses risk.
"""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.alpha.base import AlphaContext, AlphaResult, clamp01, rr_quality
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_MIN_CANDLES = 30
_MIN_RR = Decimal("1.8")
_REL_FULL = Decimal("0.05")  # |return vs universe median| at which relative-strength quality = 1


class MarketShockRelativeStrength:
    name = "market_shock_relative_strength"
    allowed_regimes = frozenset({
        ProductionRegime.trend_up,
        ProductionRegime.trend_down,
        ProductionRegime.range,
        ProductionRegime.breakout_expansion,
    })

    def evaluate(self, ctx: AlphaContext) -> AlphaResult | None:
        if ctx.active_regime not in self.allowed_regimes:
            return None
        if len(ctx.candles) < _MIN_CANDLES:
            return self._reject(ctx, "insufficient_setup_data")

        # §13.5: only fires after a confirmed market shock with stabilised breadth.
        if not ctx.market_shock_active:
            return self._reject(ctx, "no_market_shock")
        if not ctx.universe_breadth_stable:
            return self._reject(ctx, "breadth_not_stabilized")

        is_long = ctx.direction == SignalType.long
        rr = ctx.planned_rr
        if rr < _MIN_RR:
            return self._reject(ctx, "rr_below_threshold")

        rel = ctx.return_vs_universe_median
        if is_long:
            if rel <= 0:  # must have fallen LESS than the universe (relative outperformance)
                return self._reject(ctx, "did_not_outperform_universe")
            if not ctx.reclaimed_vwap:
                return self._reject(ctx, "no_vwap_reclaim")
            if not ctx.holds_higher_low:
                return self._reject(ctx, "no_higher_low")
        else:
            if rel >= 0:  # must have bounced LESS than the universe (relative laggard)
                return self._reject(ctx, "did_not_underperform_universe")
            if ctx.reclaimed_vwap:  # a short wants a FAILED reclaim
                return self._reject(ctx, "vwap_reclaimed")
            if ctx.holds_higher_low:
                return self._reject(ctx, "made_higher_low")

        rel_q = clamp01(abs(rel) / _REL_FULL)
        setup_quality = clamp01(
            Decimal("0.30") * ctx.regime_confidence
            + Decimal("0.40") * rel_q
            + Decimal("0.30") * rr_quality(rr)
        )
        return AlphaResult(
            strategy_module=self.name,
            direction=ctx.direction,
            setup_quality=setup_quality,
            trigger_quality=rel_q,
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
