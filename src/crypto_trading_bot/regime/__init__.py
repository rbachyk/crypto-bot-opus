"""RegimeRouterV2 - score-based, hysteresis-stable, multi-timeframe regime routing (CLAUDE.md §10).

This package is the production regime layer (distinct from the legacy ``features/regime.py`` hard
detector, which is left intact). Import the router and its types from here.
"""

from __future__ import annotations

from crypto_trading_bot.regime.router_v2 import (
    ProductionRegime,
    RegimeDecision,
    RegimeRouterV2,
    RegimeScores,
)

__all__ = [
    "ProductionRegime",
    "RegimeDecision",
    "RegimeRouterV2",
    "RegimeScores",
]
