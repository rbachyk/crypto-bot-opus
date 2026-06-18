"""Multi-symbol combined backtest — the canonical evaluation base.

A strategy is no longer judged on one symbol. The new base runs the full **signal → portfolio
risk → executor** path across a *basket* of symbols (via :class:`PortfolioPaperRunner`, which
holds one simulated broker per symbol and the centralized :class:`PortfolioRiskManager`), then
**combines the closed trades across symbols** into one performance picture — chronologically
interleaved so the equity curve and drawdown reflect the whole book, not a single market.

:func:`run_multi_symbol_backtest` returns the **combined** :class:`PerformanceMetrics` plus a
per-symbol breakdown, reusing the same ``compute_metrics`` the rest of the project trusts.
Deterministic; paper only. This is the foundation the strategy-combination comparison builds on.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.metrics import PerformanceMetrics, compute_metrics
from crypto_trading_bot.backtest.models import BacktestTrade
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner, PortfolioRunResult
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskManager
from crypto_trading_bot.strategies.base import Strategy


@dataclass(frozen=True)
class MultiSymbolBacktestResult:
    """The combined-across-symbols result (the canonical base) + a per-symbol breakdown."""

    symbols: list[str]
    starting_equity: Decimal
    combined: PerformanceMetrics
    per_symbol: dict[str, PerformanceMetrics]
    run: PortfolioRunResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbols": self.symbols,
            "starting_equity": str(self.starting_equity),
            "combined": self.combined.to_dict(),
            "per_symbol": {s: m.to_dict() for s, m in self.per_symbol.items()},
            "run": self.run.to_dict(),
        }


def combined_metrics(
    trades: list[BacktestTrade], *, starting_equity: Decimal
) -> PerformanceMetrics:
    """Combine trades across symbols into one metrics view (interleaved by exit time)."""
    ordered = sorted(trades, key=lambda t: t.exit_time)
    return compute_metrics(ordered, starting_equity=starting_equity)


def run_multi_symbol_backtest(
    *,
    manager: PortfolioRiskManager,
    strategies: dict[str, Strategy],
    candles_by_symbol: dict[str, list[Kline]],
    trading_mode: TradingMode,
    starting_equity: Decimal = Decimal("100"),
    be_trigger_r: Decimal = Decimal("1.0"),
    max_holding_bars: int | None = None,
) -> MultiSymbolBacktestResult:
    """Run the basket through signal → risk → executor and return combined + per-symbol metrics."""
    runner = PortfolioPaperRunner(
        manager=manager,
        strategies=strategies,
        trading_mode=trading_mode,
        starting_equity=starting_equity,
        be_trigger_r=be_trigger_r,
        max_holding_bars=max_holding_bars,
    )
    run = runner.run(candles_by_symbol)
    symbols = list(candles_by_symbol)

    combined = combined_metrics(run.trades, starting_equity=starting_equity)
    per_symbol: dict[str, PerformanceMetrics] = {}
    for symbol in symbols:
        sym_trades = [t for t in run.trades if t.symbol == symbol]
        if sym_trades:
            per_symbol[symbol] = combined_metrics(sym_trades, starting_equity=starting_equity)

    return MultiSymbolBacktestResult(
        symbols=symbols,
        starting_equity=starting_equity,
        combined=combined,
        per_symbol=per_symbol,
        run=run,
    )
