"""Candidate signals and ranked allocation (``CLAUDE.md`` §11).

Alpha/strategy modules emit :class:`~crypto_trading_bot.signals.candidates.CandidateSignal` objects
rather than immediately-selected trades. Each decision cycle every active symbol is scanned, all
candidates are collected, hard gates reject the unsafe ones, the survivors are scored and ranked,
and only the top candidate(s) are submitted to portfolio risk. This replaces the old
first-valid / symbol-order selection, which could spend the risk budget on the noisiest symbol
instead of the best risk-adjusted one.
"""

from __future__ import annotations

from crypto_trading_bot.signals.candidates import (
    NO_TRADE_REGIMES,
    CandidateSignal,
    HardRejectionReason,
    SelectionResult,
    SelectionStatus,
    apply_hard_gate,
    rank_and_select,
    score_candidate,
)

__all__ = [
    "NO_TRADE_REGIMES",
    "CandidateSignal",
    "HardRejectionReason",
    "SelectionResult",
    "SelectionStatus",
    "apply_hard_gate",
    "rank_and_select",
    "score_candidate",
]
