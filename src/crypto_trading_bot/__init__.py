"""crypto-trading-bot — Claude Opus implementation.

An autonomous, risk-controlled crypto futures trading platform for Bybit.

This is the *Opus* implementation. The Codex (``crypto-trading-bot-codex``) and
Claude (``crypto-trading-bot-claude``) implementations are separate codebases and
must use separate instances, accounts, and infrastructure for clean A/B/C testing.

Only Phase 0 (repository/master plan) and Phase 1 (skeleton, typed settings,
logging, domain models, safety/instance-isolation validation) are implemented here.
Database persistence, market data ingestion, exchange execution, the dashboard, and
live trading are intentionally **not** implemented yet.
"""

from __future__ import annotations

__version__ = "0.0.1"

__all__ = ["__version__"]
