"""Performance breakdowns by dimension (Phase 10).

Group closed trades by a key (side, strategy, strategy version, session/hour, …)
and compute after-cost metrics per group. Regime breakdown is supported but the
``regime`` field is unpopulated until **Phase 11** (documented placeholder).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from crypto_trading_bot.analytics.metrics import PerformanceMetrics, compute_metrics
from crypto_trading_bot.serialization import decimal_str

if TYPE_CHECKING:
    from crypto_trading_bot.backtest.models import BacktestTrade

KeyFn = Callable[["BacktestTrade"], str]


def breakdown(
    trades: Sequence[BacktestTrade], key_fn: KeyFn, *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    """Group trades by ``key_fn(trade)`` and compute metrics per group."""
    groups: dict[str, list[BacktestTrade]] = {}
    for trade in trades:
        groups.setdefault(key_fn(trade), []).append(trade)
    return {
        key: compute_metrics(group, starting_equity=starting_equity)
        for key, group in sorted(groups.items())
    }


def by_side(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    return breakdown(trades, lambda t: t.side, starting_equity=starting_equity)


def by_strategy(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    return breakdown(
        trades, lambda t: t.strategy_name or "unknown", starting_equity=starting_equity
    )


def by_strategy_version(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    return breakdown(
        trades, lambda t: t.strategy_version or "unknown", starting_equity=starting_equity
    )


def by_session(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    """By entry hour-of-day (UTC), zero-padded — a session/time-of-day breakdown."""
    return breakdown(trades, lambda t: f"{t.entry_time.hour:02d}", starting_equity=starting_equity)


def by_regime(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> dict[str, PerformanceMetrics]:
    """By regime. Until Phase 11 populates ``regime`` this groups under 'unknown'."""
    return breakdown(trades, lambda t: t.regime or "unknown", starting_equity=starting_equity)


def metrics_summary(metrics: PerformanceMetrics) -> dict[str, Any]:
    """Compact per-group summary (the full metrics object is large)."""
    return {
        "trade_count": metrics.trade_count,
        "net_profit": decimal_str(metrics.net_profit),
        "win_rate": decimal_str(metrics.win_rate),
        "expectancy": decimal_str(metrics.expectancy),
        "expectancy_r": decimal_str(metrics.expectancy_r),
        "profit_factor": decimal_str(metrics.profit_factor),
        "max_drawdown": decimal_str(metrics.max_drawdown),
    }


def breakdown_to_dict(grouped: dict[str, PerformanceMetrics]) -> dict[str, Any]:
    return {key: metrics_summary(metrics) for key, metrics in grouped.items()}
