"""Candidate score-distribution diagnostics (AGENTS P1A step 5).

Runs the multi-symbol runner over a small **synthetic** universe (offline - no DB, no network),
collecting candidates through an in-memory sink, and prints the score-bucket report. This is a
*diagnostic* of whether the fixed ``0.62`` / ``0.66`` thresholds are usable - it never tunes them.

    uv run python scripts/run_candidate_report.py
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.scoring.diagnostics import score_bucket_report
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


class _AlwaysLong(Strategy):
    name = "diag_long"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        price = history[-1].close
        return Signal(SignalType.long, stop_loss=price * D("0.98"), take_profit=price * D("1.04"))


def _series(symbol: str, base: float, drift: float, n: int) -> list[Kline]:
    out: list[Kline] = []
    for i in range(n):
        c = D(str(round(base + drift * i, 4)))
        t = _T0 + timedelta(hours=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.h1,
                open_time=t, close_time=t + timedelta(hours=1),
                open=c, high=c * D("1.004"), low=c * D("0.996"), close=c, volume=D(str(5 + i)),
            )
        )
    return out


def main() -> int:
    # A spread of trends so cross-sectional ranks differentiate the universe.
    universe = {
        "AAAUSDT": _series("AAAUSDT", 100, 0.6, 80),   # strong leader
        "BBBUSDT": _series("BBBUSDT", 100, 0.2, 80),
        "CCCUSDT": _series("CCCUSDT", 100, 0.0, 80),
        "DDDUSDT": _series("DDDUSDT", 100, -0.2, 80),
        "EEEUSDT": _series("EEEUSDT", 100, -0.5, 80),  # laggard
    }
    symbols = list(universe)
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    manager = PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )
    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=manager,
        strategies={s: _AlwaysLong() for s in symbols},
        trading_mode=TradingMode.backtest,
        candidate_sink=sink,
        market_context_symbols=(),  # no BTC/ETH in this synthetic universe -> alignment neutral
    )
    runner.run(universe)
    report = score_bucket_report(sink.recorded)
    print(json.dumps(report.to_dict(), indent=2))
    print(
        f"\n{report.total} candidates | rules>=0.62: {report.pct_rules_above_gate:.1f}% | "
        f"final>=0.66: {report.pct_final_above_gate:.1f}%  (diagnostic only)",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
