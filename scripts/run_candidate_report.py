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

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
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


def _series(symbol: str, base: float, drift_pct: float, n: int) -> list[Kline]:
    # 15m candles with a per-bar percentage drift, so the regime router can form a view.
    out: list[Kline] = []
    p = base
    for i in range(n):
        nxt = p * (1 + drift_pct)
        t = _T0 + timedelta(minutes=15 * i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m15,
                open_time=t, close_time=t + timedelta(minutes=15),
                open=D(str(round(p, 4))), high=D(str(round(max(p, nxt) * 1.0008, 4))),
                low=D(str(round(min(p, nxt) * 0.9992, 4))), close=D(str(round(nxt, 4))),
                volume=D(str(5 + i)),
            )
        )
        p = nxt
    return out


def main() -> int:
    # A spread of trends so cross-sectional ranks differentiate the universe.
    universe = {
        "AAAUSDT": _series("AAAUSDT", 100, 0.005, 130),   # strong leader
        "BBBUSDT": _series("BBBUSDT", 100, 0.002, 130),
        "CCCUSDT": _series("CCCUSDT", 100, 0.0, 130),
        "DDDUSDT": _series("DDDUSDT", 100, -0.002, 130),
        "EEEUSDT": _series("EEEUSDT", 100, -0.004, 130),  # laggard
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
        regime_router=RegimeRouterV2(),  # P1B: real regime_confidence + setup_quality
        alpha_modules=PRODUCTION_MODULES,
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
