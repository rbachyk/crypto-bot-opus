"""RulesScoreV1 - deterministic candidate quality score (``CLAUDE.md`` §11).

The rules score is a fixed-weight blend of seven quality components, each a normalised value in
``[0, 1]``. The weights are constants and must **not** be tuned on backtest output - a scoring
layer that is fitted to the test set is just another form of overfitting.

Penalties (correlation / slippage / crowding / transition) are tracked separately on the candidate
and are subtracted once, at the **final** (hybrid) score - see :mod:`scoring.hybrid_score`. They are
deliberately *not* folded into ``rules_score`` so they are never double-counted: ``CLAUDE.md`` §12
subtracts them from ``final_score`` explicitly, so ``rules_score`` here is the penalty-free quality
of the setup, and the ``rules_score >= 0.62`` gate is a gate on setup quality alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

_ZERO = Decimal("0")
_ONE = Decimal("1")

# RulesScoreV1 component weights (CLAUDE.md §11). Sum == 1.00. Fixed; do not optimise on backtest.
W_REGIME_CONFIDENCE = Decimal("0.22")
W_SETUP_QUALITY = Decimal("0.18")
W_RELATIVE_STRENGTH = Decimal("0.18")
W_LIQUIDITY = Decimal("0.12")
W_VOLATILITY = Decimal("0.10")
W_RR = Decimal("0.10")
W_MARKET_ALIGNMENT = Decimal("0.10")

# Penalty caps (CLAUDE.md §11). A penalty input is a fraction in [0, 1] of its cap.
CAP_CORRELATION = Decimal("0.20")
CAP_SLIPPAGE = Decimal("0.20")
CAP_CROWDING = Decimal("0.15")
PENALTY_TRANSITION = Decimal("0.15")  # binary: applied in full when in transition, else zero.


def _clamp01(value: Decimal) -> Decimal:
    if value < _ZERO:
        return _ZERO
    if value > _ONE:
        return _ONE
    return value


@dataclass(frozen=True)
class ScoreComponents:
    """The seven normalised RulesScoreV1 quality components, each in ``[0, 1]``.

    A component of ``0.5`` is the neutral / unknown default, so a candidate that lacks a feature is
    neither rewarded nor punished for it. Values outside ``[0, 1]`` are clamped on scoring.
    """

    regime_confidence: Decimal = Decimal("0.5")
    setup_quality: Decimal = Decimal("0.5")
    relative_strength: Decimal = Decimal("0.5")
    liquidity: Decimal = Decimal("0.5")
    volatility: Decimal = Decimal("0.5")
    rr: Decimal = Decimal("0.5")
    market_alignment: Decimal = Decimal("0.5")

    def as_dict(self) -> dict[str, str]:
        return {
            "regime_confidence": str(self.regime_confidence),
            "setup_quality": str(self.setup_quality),
            "relative_strength": str(self.relative_strength),
            "liquidity": str(self.liquidity),
            "volatility": str(self.volatility),
            "rr": str(self.rr),
            "market_alignment": str(self.market_alignment),
        }


@dataclass(frozen=True)
class Penalties:
    """Penalty fractions in ``[0, 1]``; each is multiplied by its cap at the final score.

    ``transition`` is binary (``True`` applies the full ``-0.15``). The others are continuous
    fractions of their caps (e.g. ``correlation=1.0`` → the full ``-0.20``).
    """

    correlation: Decimal = _ZERO
    slippage: Decimal = _ZERO
    crowding: Decimal = _ZERO
    transition: bool = False

    def as_dict(self) -> dict[str, str]:
        return {
            "correlation": str(self.correlation),
            "slippage": str(self.slippage),
            "crowding": str(self.crowding),
            "transition": "1" if self.transition else "0",
        }


def rules_score(components: ScoreComponents) -> Decimal:
    """Compute the penalty-free RulesScoreV1 quality score in ``[0, 1]`` (CLAUDE.md §11)."""
    total = (
        W_REGIME_CONFIDENCE * _clamp01(components.regime_confidence)
        + W_SETUP_QUALITY * _clamp01(components.setup_quality)
        + W_RELATIVE_STRENGTH * _clamp01(components.relative_strength)
        + W_LIQUIDITY * _clamp01(components.liquidity)
        + W_VOLATILITY * _clamp01(components.volatility)
        + W_RR * _clamp01(components.rr)
        + W_MARKET_ALIGNMENT * _clamp01(components.market_alignment)
    )
    return _clamp01(total)


def penalty_total(penalties: Penalties) -> Decimal:
    """Total penalty magnitude (>= 0) to subtract from the final score (CLAUDE.md §11-§12)."""
    return (
        CAP_CORRELATION * _clamp01(penalties.correlation)
        + CAP_SLIPPAGE * _clamp01(penalties.slippage)
        + CAP_CROWDING * _clamp01(penalties.crowding)
        + (PENALTY_TRANSITION if penalties.transition else _ZERO)
    )
