"""Backtesting framework (Phase 4).

Builds a deterministic, conservative, candle-based backtester. This is the *frame-
work*, not a profitable strategy — positive backtest results do **not** prove live
profitability. No risk engine, paper/shadow/demo/live trading, private API, or order
placement is involved.
"""

from __future__ import annotations

from crypto_trading_bot.backtest.costs import ZERO_COST_MODEL, ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine, BacktestError, BacktestResult
from crypto_trading_bot.backtest.models import (
    AmbiguityPolicy,
    BacktestConfig,
    BacktestTrade,
    ExitReason,
)
from crypto_trading_bot.backtest.sources import (
    klines_from_dicts,
    klines_from_repository,
    load_klines_from_json,
)

__all__ = [
    "ZERO_COST_MODEL",
    "AmbiguityPolicy",
    "BacktestConfig",
    "BacktestEngine",
    "BacktestError",
    "BacktestResult",
    "BacktestTrade",
    "ConservativeCostModel",
    "ExitReason",
    "klines_from_dicts",
    "klines_from_repository",
    "load_klines_from_json",
]
