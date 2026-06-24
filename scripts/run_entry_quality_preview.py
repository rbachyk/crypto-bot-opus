"""Offline entry-quality preview: run the canonical pipeline on a symbol subset and print the
per-module / per-regime breakdown (same metrics as the persisted entry_quality_report.json).

Usage: uv run python scripts/run_entry_quality_preview.py [SYM1 SYM2 ...]
Defaults to a 10-symbol liquid subset of data/historical. Reusable across the entry-rework so every
fix is measured the same way.
"""

from __future__ import annotations

import sys
from pathlib import Path

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.analytics.entry_quality import entry_quality_breakdown, format_breakdown
from crypto_trading_bot.data.historical_csv import load_directory
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research.steps import (
    _entry_quality_records,
    _label_all_candidates,
    _WarmupOnly,
    build_research_manager,
)

_DEFAULT = ["AAVEUSDT", "ADAUSDT", "AVAXUSDT", "APTUSDT", "AXSUSDT", "ALICEUSDT",
            "AEROUSDT", "1000PEPEUSDT", "BICOUSDT", "BEATUSDT"]


def main() -> None:
    syms = sys.argv[1:] or _DEFAULT
    data = {s: r.candles for s, r in load_directory(Path("data/historical"), syms).items()
            if r.candles}
    print(f"loaded {len(data)} symbols", flush=True)
    names = list(data)
    sink = ListCandidateSink()
    PortfolioPaperRunner(
        manager=build_research_manager(names), strategies={s: _WarmupOnly() for s in names},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES,
    ).run_multi_timeframe(data)
    _label_all_candidates(sink, data)
    breakdown = entry_quality_breakdown(_entry_quality_records(sink, data))
    print(format_breakdown(breakdown))
    print("\nDONE", flush=True)


if __name__ == "__main__":
    main()
