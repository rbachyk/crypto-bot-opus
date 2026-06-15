"""Deterministic strategy interface and the available strategies.

Strategies are pure, deterministic signal generators. They **propose** entries with
a stop and target; they never place orders, size positions, size risk, or contact
an exchange. The backtest engine and the risk engine decide what to do with a
proposal — the deterministic risk engine has final authority.

* ``MovingAverageTrendPullback`` — Phase 4 baseline for *framework validation only*.
* ``VolatilityExpansionBreakoutStrategy`` — Phase 12, the first serious candidate
  (compression → expansion → confirmation → cost filter).
* ``RegimeTrendContinuationStrategy`` — Phase 13, regime-aware trend continuation
  (trend regime → valid pullback → continuation trigger → cost filter).

Both serious candidates are **disabled for demo/live by default** until the validation
gates pass.
"""

from __future__ import annotations

from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy, no_trade
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from crypto_trading_bot.strategies.mean_reversion import (
    RangeMeanReversionConfig,
    RangeMeanReversionVWAPStrategy,
)
from crypto_trading_bot.strategies.registry import (
    StrategyEntry,
    StrategyRegistry,
    ValidationStatus,
    build_default_registry,
    modes_for_status,
)
from crypto_trading_bot.strategies.router import (
    RouterDecision,
    StrategyRejection,
    StrategyRouter,
)
from crypto_trading_bot.strategies.trend_continuation import (
    RegimeTrendContinuationStrategy,
    TrendContinuationConfig,
)
from crypto_trading_bot.strategies.volatility_breakout import (
    VolatilityBreakoutConfig,
    VolatilityExpansionBreakoutStrategy,
)

__all__ = [
    "FLAT",
    "MovingAverageTrendPullback",
    "RangeMeanReversionConfig",
    "RangeMeanReversionVWAPStrategy",
    "RegimeTrendContinuationStrategy",
    "RouterDecision",
    "Signal",
    "SignalType",
    "Strategy",
    "StrategyEntry",
    "StrategyRegistry",
    "StrategyRejection",
    "StrategyRouter",
    "TrendContinuationConfig",
    "ValidationStatus",
    "VolatilityBreakoutConfig",
    "VolatilityExpansionBreakoutStrategy",
    "build_default_registry",
    "modes_for_status",
    "no_trade",
]
