"""Deterministic config-version hashing for backtest runs (Phase 10).

A ``config_version`` is a short hash over the strategy (name + version + params),
the cost model, and the backtest config. It lets reports attribute results to an
exact configuration and helps track tested configurations (overfitting hygiene).
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from crypto_trading_bot.backtest.costs import ConservativeCostModel
    from crypto_trading_bot.backtest.models import BacktestConfig
    from crypto_trading_bot.strategies.base import Strategy


def config_signature(
    strategy: Strategy, cost_model: ConservativeCostModel, config: BacktestConfig
) -> dict[str, Any]:
    """A deterministic, JSON-serializable description of the run configuration."""
    return {
        "strategy": {
            "name": strategy.name,
            "version": strategy.version,
            "params": strategy.params(),
        },
        "cost_model": cost_model.signature(),
        "config": {
            "starting_equity": str(config.starting_equity),
            "risk_per_trade_pct": str(config.risk_per_trade_pct),
            "max_leverage": str(config.max_leverage),
            "max_holding_bars": config.max_holding_bars,
            "ambiguity_policy": config.ambiguity_policy.value,
        },
    }


def config_version(
    strategy: Strategy, cost_model: ConservativeCostModel, config: BacktestConfig
) -> str:
    """Short stable hash of :func:`config_signature` (16 hex chars)."""
    blob = json.dumps(
        config_signature(strategy, cost_model, config), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
