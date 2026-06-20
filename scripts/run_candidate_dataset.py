"""Offline historical candidate-dataset run (P1C).

Runs the full multi-timeframe pipeline (1m -> 5m/15m/1h/4h) + RegimeRouterV2 + alpha modules +
scoring + ranking over **historical 1m candles**, and exports every generated candidate (selected
*and* rejected) to CSV. No live exchange calls, no demo/mainnet - pure research data generation.

Two input modes:

* ``--synthetic`` (default): generate a deterministic 1m universe so the script always runs without
  any data files - useful for smoke-testing the pipeline.
* ``--input <dir>``: read per-symbol 1m CSVs named ``<SYMBOL>_1m.csv`` (columns
  ``open_time,open,high,low,close,volume[,turnover]``; ISO or epoch-ms timestamps).

    uv run python scripts/run_candidate_dataset.py --synthetic --bars 7500 \
        --symbols AAAUSDT,BBBUSDT,CCCUSDT --output data/candidate_events_sample.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.ml.candidate_dataset import candidate_to_event
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.scoring.diagnostics import score_bucket_report
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)

_CSV_COLUMNS = [
    "candidate_id", "timestamp", "symbol", "strategy_module", "direction",
    "active_regime", "regime_confidence", "trend_score", "range_score", "breakout_score",
    "chop_score", "entry_planned", "stop_planned", "tp_planned", "rr_planned",
    "relative_strength_rank_1h", "relative_strength_rank_4h", "volume_rank", "liquidity_rank",
    "volatility_percentile", "setup_quality", "rules_score", "hybrid_score",
    "selection_status", "selected_for_execution", "hard_rejection_reason",
    "outcome_R", "MFE_R", "MAE_R", "hit_stop_first", "positive_R", "time_to_exit",
]


class _AlwaysLong(Strategy):
    name = "always_long"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        p = history[-1].close
        return Signal(SignalType.long, stop_loss=p * D("0.98"), take_profit=p * D("1.06"))


def _synthetic_1m(symbol: str, n: int, drift: float) -> list[Kline]:
    out: list[Kline] = []
    p = 100.0
    for i in range(n):
        nxt = p * (1 + drift)
        t = _T0 + timedelta(minutes=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                open_time=t, close_time=t + timedelta(minutes=1),
                open=D(str(round(p, 4))), high=D(str(round(max(p, nxt) * 1.0003, 4))),
                low=D(str(round(min(p, nxt) * 0.9997, 4))), close=D(str(round(nxt, 4))),
                volume=D(str(1 + i % 10)), turnover=D("100"),
            )
        )
        p = nxt
    return out


def _read_1m_csv(path: Path, symbol: str) -> list[Kline]:
    out: list[Kline] = []
    with path.open() as fh:
        for row in csv.DictReader(fh):
            ot = _parse_ts(row["open_time"])
            out.append(
                Kline(
                    exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                    open_time=ot, close_time=ot + timedelta(minutes=1),
                    open=D(row["open"]), high=D(row["high"]), low=D(row["low"]),
                    close=D(row["close"]), volume=D(row["volume"]),
                    turnover=D(row["turnover"]) if row.get("turnover") else None,
                )
            )
    return out


def _parse_ts(value: str) -> datetime:
    if value.isdigit():
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _load(args: argparse.Namespace, symbols: list[str]) -> dict[str, list[Kline]]:
    if args.input:
        base = Path(args.input)
        return {s: _read_1m_csv(base / f"{s}_1m.csv", s) for s in symbols}
    drifts = [0.0008, 0.0002, 0.0, -0.0002, -0.0006]
    return {s: _synthetic_1m(s, args.bars, drifts[i % len(drifts)]) for i, s in enumerate(symbols)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Offline historical candidate-dataset run (P1C).")
    p.add_argument("--symbols", default="AAAUSDT,BBBUSDT,CCCUSDT")
    p.add_argument("--synthetic", action="store_true", default=True)
    p.add_argument(
        "--input", default=None, help="dir of <SYMBOL>_1m.csv files (overrides synthetic)"
    )
    p.add_argument("--bars", type=int, default=7500, help="synthetic 1m bars per symbol")
    p.add_argument("--output", default="data/candidate_events_sample.csv")
    args = p.parse_args(argv)

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    candles_1m = _load(args, symbols)

    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    manager = PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )
    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=manager, strategies={s: _AlwaysLong() for s in symbols},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES,
    )
    result = runner.run_multi_timeframe(candles_1m)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _export(sink, out_path)

    report = score_bucket_report(sink.recorded)
    print(
        f"candidates={result.candidates_generated} exported={len(sink.recorded)} -> {out_path}",
        file=sys.stderr,
    )
    print(
        f"by_regime={report.by_regime} rejections={report.rejections_by_reason}",
        file=sys.stderr,
    )
    return 0


def _export(sink: ListCandidateSink, path: Path) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_COLUMNS)
        writer.writeheader()
        for c in sink.recorded:
            event = candidate_to_event(c, bot_instance_id="opus", trading_mode="backtest")
            outcome = sink.outcomes.get(c.candidate_id)
            if outcome is not None:
                event.outcome_R = outcome.realized_R
                event.MFE_R = outcome.MFE_R
                event.MAE_R = outcome.MAE_R
                event.hit_stop_first = outcome.hit_stop_first
                event.positive_R = outcome.positive_R
                event.time_to_exit = outcome.time_to_exit_bars
            writer.writerow({col: _cell(getattr(event, col, None)) for col in _CSV_COLUMNS})


def _cell(value: object) -> str:
    return "" if value is None else str(value)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
