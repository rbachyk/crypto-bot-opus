"""Canonical alpha candidate generation (P2J).

The alpha modules in this package *score* a proposed setup; they do not invent its geometry. This
module is the missing generator: given a symbol's regime and closed candles, it derives the
**direction** the regime supports, computes a deterministic **entry / stop / take-profit** geometry,
and runs the regime-matching alpha module to validate + score it. The result is a real
:class:`AlphaResult` whose ``strategy_module`` is the actual module name (never ``always_long``) and
whose ``direction`` can be long *or* short.

It is pure and deterministic (no PnL fitting): the same regime + candles always produce the same
geometry. Used by the research/paper runner today and reusable by demo later - it never places an
order or touches the exchange.

Direction by regime (CLAUDE.md §10/§13):

* ``trend_up`` -> long (RelativeStrengthPullback), ``trend_down`` -> short.
* ``breakout_expansion`` -> the breakout bar's direction (CompressionBreakoutRanked).
* ``range`` -> both directions proposed; FailedBreakoutTrap keeps only the side that actually faded.
* ``no_trade_chop`` / transition -> nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.alpha.base import AlphaContext, AlphaModule, AlphaResult
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.regime import features as feat
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

_ZERO = Decimal("0")
_ONE = Decimal("1")
RR_TARGET = Decimal("2.0")  # planned RR the geometry aims for (>= every module's minimum)
_STOP_LOOKBACK = 10  # bars used to find the protective swing
_STOP_ATR_BUFFER = Decimal("0.25")  # extra ATR beyond the swing so the stop clears noise
_ATR_PERIOD = 14
_MIN_CANDLES = 31


@dataclass(frozen=True)
class GenerationInputs:
    """Decision-time inputs for one symbol (all from candles closed by the decision bar)."""

    symbol: str
    active_regime: ProductionRegime
    regime_confidence: Decimal
    blocks_entry: bool
    candles: Sequence[Kline]
    rs_rank_1h: Decimal = Decimal("0.5")  # universe relative-strength rank (long-oriented)
    rs_rank_4h: Decimal = Decimal("0.5")
    volume_rank: Decimal = Decimal("0.5")


def directions_for_regime(
    active_regime: ProductionRegime, candles: Sequence[Kline]
) -> list[SignalType]:
    """Which trade directions the active regime supports (the module still gets final say)."""
    if active_regime == ProductionRegime.trend_up:
        return [SignalType.long]
    if active_regime == ProductionRegime.trend_down:
        return [SignalType.short]
    if active_regime == ProductionRegime.breakout_expansion:
        last = candles[-1]
        return [SignalType.long if last.close >= last.open else SignalType.short]
    if active_regime == ProductionRegime.range:
        return [SignalType.long, SignalType.short]
    return []  # no_trade_chop / anything non-tradeable


def _directional_rank(rank: Decimal, direction: SignalType) -> Decimal:
    """Longs reward leaders (high rank); shorts reward laggards (invert)."""
    return rank if direction == SignalType.long else _ONE - rank


def geometry(
    direction: SignalType, candles: Sequence[Kline], atr: Decimal
) -> tuple[Decimal, Decimal, Decimal] | None:
    """Deterministic (entry, stop, take_profit) for a direction, or ``None`` if degenerate.

    Entry is the decision bar's close. The stop sits just beyond the recent swing extreme (plus an
    ATR buffer) on the protective side; the target is ``RR_TARGET`` times the stop distance.
    """
    entry = candles[-1].close
    window = candles[-_STOP_LOOKBACK:]
    buffer = atr * _STOP_ATR_BUFFER
    if direction == SignalType.long:
        swing_low = min(c.low for c in window)
        stop = min(swing_low, entry) - buffer
        if stop >= entry:
            return None
        risk = entry - stop
        return entry, stop, entry + RR_TARGET * risk
    swing_high = max(c.high for c in window)
    stop = max(swing_high, entry) + buffer
    if stop <= entry:
        return None
    risk = stop - entry
    return entry, stop, entry - RR_TARGET * risk


def generate(modules: Sequence[AlphaModule], gi: GenerationInputs) -> list[AlphaResult]:
    """Generate scored candidate setups for one symbol (both passing and hard-gate-failed).

    Returns one :class:`AlphaResult` per (regime-matching module x supported direction) that the
    module returns - including hard-gate failures, so the caller can record rejection diagnostics.
    Empty when the regime is non-tradeable, blocks entry, or the data is insufficient.
    """
    if gi.blocks_entry or len(gi.candles) < _MIN_CANDLES:
        return []
    atr = Decimal(str(feat.atr(gi.candles, _ATR_PERIOD)))
    if atr <= 0:
        return []
    results: list[AlphaResult] = []
    for direction in directions_for_regime(gi.active_regime, gi.candles):
        geom = geometry(direction, gi.candles, atr)
        if geom is None:
            continue
        entry, stop, target = geom
        ctx = AlphaContext(
            symbol=gi.symbol,
            active_regime=gi.active_regime,
            regime_confidence=gi.regime_confidence,
            direction=direction,
            entry=entry,
            stop=stop,
            target=target,
            candles=gi.candles,
            relative_strength_rank_1h=_directional_rank(gi.rs_rank_1h, direction),
            relative_strength_rank_4h=_directional_rank(gi.rs_rank_4h, direction),
            volume_rank=gi.volume_rank,
        )
        for module in modules:
            if gi.active_regime in module.allowed_regimes:
                result = module.evaluate(ctx)
                if result is not None:
                    results.append(result)
    return results
