"""Performance analytics: deterministic metrics, equity curve, drawdown (Phase 4).

Pure functions over a list of closed trades. No I/O. All money/P&L/risk values are
:class:`decimal.Decimal`. Metric definitions follow CLAUDE.md.
"""

from __future__ import annotations

from crypto_trading_bot.analytics.breakdowns import (
    breakdown,
    breakdown_to_dict,
    by_regime,
    by_session,
    by_side,
    by_strategy,
    by_strategy_version,
    metrics_summary,
)
from crypto_trading_bot.analytics.metrics import (
    DrawdownPoint,
    EquityPoint,
    PerformanceMetrics,
    build_equity_curve,
    compute_drawdown_curve,
    compute_metrics,
)

__all__ = [
    "DrawdownPoint",
    "EquityPoint",
    "PerformanceMetrics",
    "breakdown",
    "breakdown_to_dict",
    "build_equity_curve",
    "by_regime",
    "by_session",
    "by_side",
    "by_strategy",
    "by_strategy_version",
    "compute_drawdown_curve",
    "compute_metrics",
    "metrics_summary",
]
