"""Deterministic strategy interface and the single baseline strategy (Phase 4).

Strategies are pure, deterministic signal generators. They **propose** entries with
a stop and target; they never place orders, size positions, size risk, or contact
an exchange. The backtest engine (and, in later phases, the risk engine) decide what
to do with a proposal. Only one baseline strategy exists — Phase 4 builds the
*framework*, not a profitable strategy.
"""

from __future__ import annotations

from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback

__all__ = [
    "FLAT",
    "MovingAverageTrendPullback",
    "Signal",
    "SignalType",
    "Strategy",
]
