"""Hybrid score - combine RulesScoreV1 with an optional ML signal-quality score (CLAUDE.md §12).

Two hard rules are enforced here and are not negotiable:

1. **ML can never approve a candidate the rules score rejects.** If ``rules_score < RULES_GATE``
   the final score is forced to the (penalised) rules score with no ML contribution - a high ML
   score cannot lift a weak setup over the line.
2. **When no model is available, the score is rules-only** (still minus penalties). The system must
   run, and rank, with ML completely absent.

ML is therefore a *bounded amplifier* of an already-acceptable setup, exactly as the spec requires;
it is never a trade generator and never a gate bypass. Hard candidate gates (missing stop, invalid
RR, non-tradeable regime, stale data, …) are enforced earlier still, in :mod:`signals.candidates`,
and are likewise immune to ML.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.scoring.rules_score import Penalties, penalty_total

_ZERO = Decimal("0")
_ONE = Decimal("1")

# Hybrid blend weights (CLAUDE.md §12).
W_RULES = Decimal("0.60")
W_ML = Decimal("0.40")

# ML sub-score weights (CLAUDE.md §12).
W_ML_EXPECTED_R = Decimal("0.45")
W_ML_PROB_POSITIVE = Decimal("0.40")
W_ML_PROB_STOP_FIRST = Decimal("0.15")

# Expected-R is clipped to this range and mapped linearly onto [0, 1].
EXPECTED_R_CLIP_LOW = Decimal("-1.0")
EXPECTED_R_CLIP_HIGH = Decimal("2.0")

# The rules score a candidate must reach before ML is allowed to matter (CLAUDE.md §11).
RULES_GATE = Decimal("0.62")


def _clamp01(value: Decimal) -> Decimal:
    if value < _ZERO:
        return _ZERO
    if value > _ONE:
        return _ONE
    return value


@dataclass(frozen=True)
class MLScores:
    """Raw ML model outputs for one candidate (CLAUDE.md §12)."""

    expected_R: Decimal
    probability_positive_R: Decimal
    probability_stop_first: Decimal


def _normalize_expected_r(expected_r: Decimal) -> Decimal:
    clipped = max(EXPECTED_R_CLIP_LOW, min(EXPECTED_R_CLIP_HIGH, expected_r))
    span = EXPECTED_R_CLIP_HIGH - EXPECTED_R_CLIP_LOW
    return _clamp01((clipped - EXPECTED_R_CLIP_LOW) / span)


def ml_score(scores: MLScores) -> Decimal:
    """Blend the ML outputs into a single ``[0, 1]`` quality score (CLAUDE.md §12)."""
    raw = (
        W_ML_EXPECTED_R * _normalize_expected_r(scores.expected_R)
        + W_ML_PROB_POSITIVE * _clamp01(scores.probability_positive_R)
        - W_ML_PROB_STOP_FIRST * _clamp01(scores.probability_stop_first)
    )
    return _clamp01(raw)


def hybrid_score(
    rules: Decimal,
    penalties: Penalties,
    ml: MLScores | None = None,
) -> Decimal:
    """Final score in ``[0, 1]`` from rules + optional ML, minus penalties (CLAUDE.md §12).

    * ``ml is None`` → rules-only: ``final = rules - penalties``.
    * ``rules < RULES_GATE`` → ML is ignored (it cannot rescue a weak setup): ``final = rules -
      penalties``.
    * otherwise → ``final = 0.60*rules + 0.40*ml_score - penalties``.
    """
    pen = penalty_total(penalties)
    if ml is None or rules < RULES_GATE:
        return _clamp01(rules - pen)
    blended = W_RULES * _clamp01(rules) + W_ML * ml_score(ml)
    return _clamp01(blended - pen)
