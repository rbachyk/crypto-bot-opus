"""Parameter-sensitivity foundation."""

from __future__ import annotations

from typing import Any

from crypto_trading_bot.backtest.sensitivity import (
    param_grid,
    parameter_sensitivity,
    summarize_sensitivity,
)
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline

MIN = 60_000


def _series(n: int) -> list:
    return [
        make_kline(
            open_ms=i * MIN,
            open=str(100 + i),
            high=str(105 + i),
            low=str(95 + i),
            close=str(100 + i),
        )
        for i in range(n)
    ]


def _factory(params: dict[str, Any]) -> MovingAverageTrendPullback:
    return MovingAverageTrendPullback(
        fast_period=int(params["fast_period"]), slow_period=int(params["slow_period"])
    )


def test_param_grid_is_cartesian_product() -> None:
    grid = param_grid(fast_period=[2, 3], slow_period=[5, 6])
    assert len(grid) == 4
    assert {"fast_period": 2, "slow_period": 5} in grid
    assert param_grid() == []


def test_sensitivity_one_row_per_config_with_distinct_versions() -> None:
    candles = _series(40)
    grid = param_grid(fast_period=[2, 3], slow_period=[5, 6])
    rows = parameter_sensitivity(candles, _factory, grid)
    assert len(rows) == 4
    # Each distinct parameter set has a distinct config_version.
    assert len({r.config_version for r in rows}) == 4
    for row in rows:
        d = row.to_dict()
        assert "net_profit" in d and "expectancy" in d and "config_version" in d
        assert d["params"]["fast_period"] in {"2", "3"}


def test_summarize_sensitivity_reports_dispersion() -> None:
    candles = _series(40)
    rows = parameter_sensitivity(candles, _factory, param_grid(fast_period=[2, 3], slow_period=[5]))
    summary = summarize_sensitivity(rows)
    assert summary["configs"] == 2
    assert {"profitable_configs", "net_profit_min", "net_profit_max", "all_profitable"} <= set(
        summary
    )


def test_empty_grid_yields_no_rows() -> None:
    assert parameter_sensitivity(_series(10), _factory, []) == []
