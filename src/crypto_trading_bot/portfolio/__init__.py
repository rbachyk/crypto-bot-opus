"""Multi-pair architecture (Phase 17).

One :class:`PairAgent` per symbol turns market data into **candidate** proposals; the
centralized :class:`PortfolioRiskManager` is the **final authority** over portfolio-level
exposure (it wraps the deterministic per-trade risk engine and adds portfolio caps). Pair
agents never execute and never bypass portfolio risk.

Conservative defaults: only the default symbol (ETHUSDT) is enabled; additional symbols
are disabled; no symbol allows ``live_mainnet``; total positions/risk are tightly capped.
"""

from __future__ import annotations

from crypto_trading_bot.portfolio.agent import AgentProposal, PairAgent, planned_risk_amount
from crypto_trading_bot.portfolio.risk_manager import (
    OpenPositionRisk,
    PortfolioDecision,
    PortfolioRiskConfig,
    PortfolioRiskManager,
    PortfolioState,
    remaining_risk_at_stop,
)
from crypto_trading_bot.portfolio.symbol_config import (
    SymbolConfig,
    SymbolRegistry,
    build_symbol_registry,
    build_symbol_registry_from_settings,
)

__all__ = [
    "AgentProposal",
    "OpenPositionRisk",
    "PairAgent",
    "PortfolioDecision",
    "PortfolioRiskConfig",
    "PortfolioRiskManager",
    "PortfolioState",
    "SymbolConfig",
    "SymbolRegistry",
    "build_symbol_registry",
    "build_symbol_registry_from_settings",
    "planned_risk_amount",
    "remaining_risk_at_stop",
]
