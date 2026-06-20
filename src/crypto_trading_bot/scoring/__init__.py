"""Deterministic candidate scoring (RulesScoreV1) and the hybrid rules+ML score.

This package implements the *measurement-stable* scoring layer specified in ``CLAUDE.md`` §11-§12.
It is intentionally deterministic and **not** optimised on backtest results: the weights are fixed
constants. ML may only ever *add* to a candidate that already clears the rules threshold - it can
never approve a candidate the rules score rejects, and it can never override a hard gate.
"""

from __future__ import annotations

from crypto_trading_bot.scoring.hybrid_score import MLScores, hybrid_score, ml_score
from crypto_trading_bot.scoring.rules_score import (
    Penalties,
    ScoreComponents,
    penalty_total,
    rules_score,
)

__all__ = [
    "MLScores",
    "Penalties",
    "ScoreComponents",
    "hybrid_score",
    "ml_score",
    "penalty_total",
    "rules_score",
]
