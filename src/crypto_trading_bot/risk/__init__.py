"""Deterministic risk engine (Phase 5).

The risk engine has **final authority** over every trade proposal. Strategies and
(later) ML may propose or filter; the engine decides whether and how much to trade,
with conservative defaults for a ~$100 account. It places no orders, contacts no
exchange, uses no private API, and never escalates risk after losses.
"""

from __future__ import annotations

from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import (
    AccountState,
    MarketConditions,
    RiskDecision,
    SymbolRules,
    TradeProposal,
)

__all__ = [
    "AccountState",
    "MarketConditions",
    "RiskConfig",
    "RiskDecision",
    "RiskEngine",
    "SymbolRules",
    "TradeProposal",
]
