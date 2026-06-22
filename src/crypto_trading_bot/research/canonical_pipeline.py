"""Shared canonical candidate generation (P2P-wire).

The single place that runs the canonical decision pipeline - regime router -> alpha modules generate
candidates -> deterministic rules/ML scoring -> ranked selection -> portfolio-risk approval - over a
frozen universe's 1m candles and returns the SELECTED candidates. Health-gated (a disabled symbol is
excluded from new entries). The shadow session reports these as order intents; the demo session
routes them to the demo execution adapter. Generation is mode-agnostic (runs the pipeline in
backtest mode to drive selection); each caller applies its own execution semantics.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from decimal import Decimal

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research.steps import _manager, _WarmupOnly
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus


def build_research_manager(
    symbols: Sequence[str], mode: TradingMode
) -> PortfolioRiskManager:
    """A permissive research portfolio-risk manager whose registry allows ``mode`` (P2P-wire).

    The single mode-parametrised builder behind the backtest/paper/demo research paths.
    """
    reg = build_symbol_registry(symbols=list(symbols))
    modes = frozenset({mode})
    for s in symbols:
        cfg = reg.get(s)
        if cfg is not None:
            reg.upsert(replace(cfg, enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=Decimal("9"), max_correlated_risk_pct=Decimal("9"),
        ),
    )


def selected_candidates(
    candles_by_symbol: dict[str, list[Kline]],
    *,
    disabled_symbols: Sequence[str] = (),
    progress_cb: Callable[[float], None] | None = None,
) -> tuple[list[CandidateSignal], list[str]]:
    """Run the canonical pipeline over the in-scope universe; return (selected, excluded_symbols).

    ``excluded_symbols`` are the health-disabled symbols dropped from new entries (never traded).
    Returns an empty selection when nothing is in scope.
    """
    disabled = set(disabled_symbols)
    excluded = sorted(s for s in candles_by_symbol if s in disabled)
    in_scope = {s: c for s, c in candles_by_symbol.items() if s not in disabled and c}
    if not in_scope:
        return [], excluded

    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=_manager(list(in_scope)),
        strategies={s: _WarmupOnly() for s in in_scope},
        trading_mode=TradingMode.backtest,
        market_context_symbols=(),
        regime_router=RegimeRouterV2(),
        alpha_modules=PRODUCTION_MODULES,
        candidate_sink=sink,
    )
    runner.run_multi_timeframe(in_scope, progress_cb=progress_cb)
    return sink.by_status(SelectionStatus.selected.value), excluded
