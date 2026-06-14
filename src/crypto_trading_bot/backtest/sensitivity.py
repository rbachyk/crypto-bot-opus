"""Parameter-sensitivity foundation (Phase 10).

Run a small grid of strategy parameters and report how metrics change — to expose
whether an apparent edge depends on one narrow threshold (an overfitting red flag).

This is a *foundation*, not an optimizer. **Do not** pick the best row and present it
as proven edge: tested configurations should be tracked and judged for robustness.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.serialization import decimal_str
from crypto_trading_bot.strategies.base import Strategy

# A factory that builds a strategy from a parameter dict.
ParamStrategyFactory = Callable[[dict[str, Any]], Strategy]


def param_grid(**axes: list[Any]) -> list[dict[str, Any]]:
    """Cartesian product of parameter axes, e.g. ``param_grid(fast=[5,10], slow=[20,30])``."""
    if not axes:
        return []
    keys = list(axes)
    return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*axes.values())]


@dataclass(frozen=True)
class SensitivityRow:
    params: dict[str, str]
    config_version: str
    trade_count: int
    net_profit: str | None
    expectancy: str | None
    expectancy_r: str | None
    profit_factor: str | None
    max_drawdown: str | None
    win_rate: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "params": self.params,
            "config_version": self.config_version,
            "trade_count": self.trade_count,
            "net_profit": self.net_profit,
            "expectancy": self.expectancy,
            "expectancy_r": self.expectancy_r,
            "profit_factor": self.profit_factor,
            "max_drawdown": self.max_drawdown,
            "win_rate": self.win_rate,
        }


def parameter_sensitivity(
    candles: Sequence[Kline],
    strategy_factory: ParamStrategyFactory,
    grid: list[dict[str, Any]],
    *,
    cost_model: ConservativeCostModel | None = None,
    config: BacktestConfig | None = None,
) -> list[SensitivityRow]:
    """Backtest each parameter set; return one row per configuration (after costs)."""
    rows: list[SensitivityRow] = []
    for params in grid:
        strategy = strategy_factory(params)
        result = BacktestEngine(strategy, cost_model=cost_model, config=config).run(candles)
        m = result.metrics
        rows.append(
            SensitivityRow(
                params=strategy.params(),
                config_version=result.config_version,
                trade_count=m.trade_count,
                net_profit=decimal_str(m.net_profit),
                expectancy=decimal_str(m.expectancy),
                expectancy_r=decimal_str(m.expectancy_r),
                profit_factor=decimal_str(m.profit_factor),
                max_drawdown=decimal_str(m.max_drawdown),
                win_rate=decimal_str(m.win_rate),
            )
        )
    return rows


def summarize_sensitivity(rows: list[SensitivityRow]) -> dict[str, Any]:
    """Dispersion of net profit across configs — a coarse robustness signal.

    A wide spread (especially sign flips) means the edge is fragile / parameter-
    dependent. This is a diagnostic, not a profitability claim.
    """
    nets = [Decimal(r.net_profit) for r in rows if r.net_profit is not None]
    if not nets:
        return {
            "configs": len(rows),
            "profitable_configs": 0,
            "net_profit_min": None,
            "net_profit_max": None,
            "all_profitable": False,
            "any_profitable": False,
        }
    return {
        "configs": len(rows),
        "profitable_configs": sum(1 for n in nets if n > 0),
        "net_profit_min": decimal_str(min(nets)),
        "net_profit_max": decimal_str(max(nets)),
        "all_profitable": all(n > 0 for n in nets),
        "any_profitable": any(n > 0 for n in nets),
    }
