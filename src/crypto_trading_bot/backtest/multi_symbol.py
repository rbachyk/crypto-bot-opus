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
from crypto_trading_bot.backtest.gate_a import GateACriteria, GateAEvaluation, evaluate_gate_a
from crypto_trading_bot.backtest.models import BacktestTrade
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.portfolio_runner import (
    PortfolioPaperRunner,
    PortfolioRunResult,
    ProgressCallback,
    StatsCallback,
)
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
    progress_cb: ProgressCallback | None = None,
    stats_cb: StatsCallback | None = None,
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
    run = runner.run(candles_by_symbol, progress_cb=progress_cb, stats_cb=stats_cb)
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


@dataclass(frozen=True)
class MultiSymbolOOSResult:
    """In-sample / out-of-sample split of the combined base, with the Gate A verdict on OOS.

    The validation gate is applied to the **combined out-of-sample** metrics — the multi-symbol
    number — not a single symbol. ``gate.passed`` is research evidence, never an auto-promotion.
    """

    oos_fraction: Decimal
    full: MultiSymbolBacktestResult
    in_sample: MultiSymbolBacktestResult
    out_of_sample: MultiSymbolBacktestResult
    gate: GateAEvaluation

    def to_dict(self) -> dict[str, Any]:
        return {
            "oos_fraction": str(self.oos_fraction),
            "full": self.full.to_dict(),
            "in_sample": self.in_sample.to_dict(),
            "out_of_sample": self.out_of_sample.to_dict(),
            "gate": self.gate.to_dict(),
        }


def run_multi_symbol_oos(
    *,
    manager: PortfolioRiskManager,
    strategies: dict[str, Strategy],
    candles_by_symbol: dict[str, list[Kline]],
    trading_mode: TradingMode,
    starting_equity: Decimal = Decimal("100"),
    oos_fraction: Decimal = Decimal("0.3"),
    criteria: GateACriteria | None = None,
    be_trigger_r: Decimal = Decimal("1.0"),
    max_holding_bars: int | None = None,
    progress_cb: ProgressCallback | None = None,
    stats_cb: StatsCallback | None = None,
) -> MultiSymbolOOSResult:
    """Run full / in-sample / out-of-sample combined backtests and apply Gate A to combined OOS.

    Each symbol's candles are split chronologically at ``1 - oos_fraction``; the strategies are
    deterministic/stateless so re-running on each segment is sound. Gate A is conservative and
    pure (``backtest/gate_a.py``); a pass is evidence for a human review of promotion, not an
    automatic enablement.
    """
    frac = float(oos_fraction)
    is_candles: dict[str, list[Kline]] = {}
    oos_candles: dict[str, list[Kline]] = {}
    for symbol, candles in candles_by_symbol.items():
        split = int(len(candles) * (1.0 - frac))
        is_candles[symbol] = candles[:split]
        oos_candles[symbol] = candles[split:]

    # The job runs three passes (full / in-sample / out-of-sample). Weight each pass's reported
    # progress by its share of the total bars so the per-run bar advances smoothly start→finish.
    def _bars(data: dict[str, list[Kline]]) -> int:
        return min((len(c) for c in data.values()), default=0)

    weights = [_bars(candles_by_symbol), _bars(is_candles), _bars(oos_candles)]
    total = sum(weights) or 1
    offsets = [0, weights[0], weights[0] + weights[1]]

    def _run(data: dict[str, list[Kline]], pass_idx: int) -> MultiSymbolBacktestResult:
        sub_cb: ProgressCallback | None = None
        if progress_cb is not None:
            base, span = offsets[pass_idx] / total, weights[pass_idx] / total
            sub_cb = lambda frac: progress_cb(base + frac * span)  # noqa: E731
        # Live partial stats only on the full pass — it produces the headline trade_count/net,
        # and runs first, so the row fills in while the (longest) pass is computing.
        pass_stats = stats_cb if pass_idx == 0 else None
        return run_multi_symbol_backtest(
            manager=manager,
            strategies=strategies,
            candles_by_symbol=data,
            trading_mode=trading_mode,
            starting_equity=starting_equity,
            be_trigger_r=be_trigger_r,
            max_holding_bars=max_holding_bars,
            progress_cb=sub_cb,
            stats_cb=pass_stats,
        )

    full = _run(candles_by_symbol, 0)
    in_sample = _run(is_candles, 1)
    out_of_sample = _run(oos_candles, 2)
    if progress_cb is not None:
        progress_cb(1.0)
    gate = evaluate_gate_a(out_of_sample.combined, criteria=criteria)
    return MultiSymbolOOSResult(
        oos_fraction=oos_fraction,
        full=full,
        in_sample=in_sample,
        out_of_sample=out_of_sample,
        gate=gate,
    )
