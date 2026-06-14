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
from crypto_trading_bot.backtest.sensitivity import (
    SensitivityRow,
    param_grid,
    parameter_sensitivity,
    summarize_sensitivity,
)
from crypto_trading_bot.backtest.sources import (
    klines_from_dicts,
    klines_from_repository,
    load_klines_from_json,
)
from crypto_trading_bot.backtest.versioning import config_signature, config_version
from crypto_trading_bot.backtest.walkforward import (
    OutOfSampleReport,
    chronological_split,
    out_of_sample_report,
    walk_forward_windows,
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
    "OutOfSampleReport",
    "SensitivityRow",
    "chronological_split",
    "config_signature",
    "config_version",
    "klines_from_dicts",
    "klines_from_repository",
    "load_klines_from_json",
    "out_of_sample_report",
    "param_grid",
    "parameter_sensitivity",
    "summarize_sensitivity",
    "walk_forward_windows",
]
