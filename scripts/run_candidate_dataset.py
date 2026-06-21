"""Offline historical candidate-dataset evidence run (P2A).

Runs the full multi-timeframe pipeline (1m -> 5m/15m/1h/4h) + RegimeRouterV2 + alpha modules +
scoring + ranking over **historical 1m candles**, exports every generated candidate (selected and
rejected) to CSV, and writes a candidate-dataset evidence report (JSON) including ML-readiness,
outcome-bucket diagnostics, label validation, and timeframe + historical data quality. No live
exchange calls, no demo/mainnet - pure research data generation.

Input modes:

* ``--input <dir>``: read real Bybit-style per-symbol 1m CSVs; the universe builder selects the top
  ``--universe-size`` eligible symbols by the liquidity proxy.
* ``--synthetic`` (default): generate a deterministic 1m universe. ``--symbols`` may be an integer
  count (e.g. ``50``) or a comma-separated symbol list.

    uv run python scripts/run_candidate_dataset.py --input data/historical \
        --start 2024-01-01 --end 2024-03-01 --universe-size 50 \
        --output data/candidate_events.csv --report data/candidate_dataset_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.data.historical_csv import aggregate_quality, load_directory
from crypto_trading_bot.data.timeframes import build_timeframes
from crypto_trading_bot.data.universe import build_universe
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
from crypto_trading_bot.scoring.diagnostics import (
    ml_readiness,
    outcome_bucket_report,
    score_bucket_report,
    timeframe_data_quality,
    validate_outcome_labels,
)
from crypto_trading_bot.signals.candidates import SelectionStatus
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


class _WarmupOnly(Strategy):
    """Placeholder strategy (broker keys + warmup only); candidates come from the alpha modules.

    P2J: the canonical decision path GENERATES candidates from the alpha modules (real long/short
    geometry + module name), so no candidate is ever attributed to ``always_long``.
    """

    name = "warmup_only"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return Signal(SignalType.flat)


def _synthetic_1m(symbol: str, n: int, drift: float) -> list[Kline]:
    # A drift + slow oscillation so the regime router sees real trend / range / breakout structure
    # for the alpha modules to find setups in (a perfectly smooth line yields no tradeable setup).
    out: list[Kline] = []
    p = 100.0
    for i in range(n):
        osc = math.sin(i / 15.0) * 0.004
        nxt = p * (1 + drift + osc)
        t = _T0 + timedelta(minutes=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                open_time=t, close_time=t + timedelta(minutes=1),
                open=D(str(round(p, 4))), high=D(str(round(max(p, nxt) * 1.0008, 4))),
                low=D(str(round(min(p, nxt) * 0.9992, 4))), close=D(str(round(nxt, 4))),
                volume=D(str(1 + i % 10)), turnover=D("100"),
            )
        )
        p = nxt
    return out


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _synthetic_symbols(spec: str, default_count: int) -> list[str]:
    if spec.isdigit():
        return [f"SYN{i:03d}USDT" for i in range(int(spec))]
    return [s.strip().upper() for s in spec.split(",") if s.strip()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Offline historical candidate-dataset evidence run.")
    p.add_argument("--symbols", default="AAAUSDT,BBBUSDT,CCCUSDT", help="list or an integer count")
    p.add_argument("--input", default=None, help="dir of <SYMBOL>_1m.csv files (real data)")
    p.add_argument("--synthetic", action="store_true", default=True)
    p.add_argument("--bars", type=int, default=7500, help="synthetic 1m bars per symbol")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--universe-size", type=int, default=50)
    p.add_argument("--output", default="data/candidate_events.csv")
    p.add_argument("--report", default="data/candidate_dataset_report.json")
    args = p.parse_args(argv)

    start, end = _parse_dt(args.start), _parse_dt(args.end)
    candles_1m, historical = _load(args, start, end)
    if not candles_1m:
        print("no usable symbols after loading/validation.", file=sys.stderr)
        return 1

    symbols = list(candles_1m)
    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=_manager(symbols), strategies={s: _WarmupOnly() for s in symbols},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES,
    )
    result = runner.run_multi_timeframe(candles_1m)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _export_csv(sink, out_path)

    report = _build_report(sink, candles_1m, historical=historical, start=start, end=end)
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2))

    ml = report["ml_readiness"]
    print(
        f"candidates={result.candidates_generated} exported={len(sink.recorded)} -> {out_path}\n"
        f"report -> {report_path} | ml_ready={ml['ml_ready']} blockers={ml['ml_blockers']}",
        file=sys.stderr,
    )
    return 0


def _manager(symbols: list[str]) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )


def _load(
    args: argparse.Namespace, start: datetime | None, end: datetime | None
) -> tuple[dict[str, list[Kline]], dict[str, object] | None]:
    if args.input:
        directory = Path(args.input)
        requested = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        results = load_directory(directory, requested, start=start, end=end)
        historical = aggregate_quality(
            {s: r.quality for s, r in results.items()}, start=start, end=end
        )
        selection = build_universe(
            {s: r.quality for s, r in results.items()}, size=args.universe_size
        )
        candles = {s: results[s].candles for s in selection.selected if results[s].candles}
        return candles, historical
    drifts = [0.0008, 0.0002, 0.0, -0.0002, -0.0006, 0.0005, -0.0003]
    symbols = _synthetic_symbols(args.symbols, args.universe_size)
    candles = {
        s: _synthetic_1m(s, args.bars, drifts[i % len(drifts)]) for i, s in enumerate(symbols)
    }
    return candles, None


def _build_report(
    sink: ListCandidateSink,
    candles_1m: dict[str, list[Kline]],
    *,
    historical: dict[str, object] | None,
    start: datetime | None,
    end: datetime | None,
) -> dict[str, object]:
    recorded = sink.recorded
    outcomes = sink.outcomes
    selected = [c for c in recorded if c.selection_status == SelectionStatus.selected.value]
    executed = [c for c in selected if c.candidate_id in outcomes]
    score_report = score_bucket_report(recorded)
    labels = validate_outcome_labels(recorded, outcomes)

    eligible_symbols = (
        int(historical["eligible_symbols"]) if historical else len(candles_1m)  # type: ignore[arg-type]
    )
    date_range_days = _date_range_days(candles_1m, start, end)
    historical_passed = (
        not historical["symbols_with_invalid_rows"] if historical else True  # type: ignore[index]
    )
    readiness = ml_readiness(
        total_candidates=len(recorded),
        executed_selected_candidates=len(executed),
        candidates_with_outcome_labels=len(outcomes),
        eligible_symbols=eligible_symbols,
        date_range_days=date_range_days,
        label_leakage_check_passed=bool(labels["label_leakage_check_passed"]),
        historical_data_quality_passed=historical_passed,
    )
    return {
        "total_candidates": len(recorded),
        "selected_candidates": len(selected),
        "rejected_candidates": sum(
            1 for c in recorded if c.selection_status.startswith("rejected")
        ),
        "executed_selected_candidates": len(executed),
        "candidates_with_outcome_labels": len(outcomes),
        "candidate_count_by_symbol": dict(Counter(c.symbol for c in recorded)),
        "candidate_count_by_strategy_module": dict(Counter(c.strategy_module for c in recorded)),
        "candidate_count_by_active_regime": dict(score_report.by_regime),
        "selected_count_by_active_regime": dict(score_report.selected_by_regime),
        "rejection_reason_counts": dict(score_report.rejections_by_reason),
        "score_distribution": dict(score_report.by_bucket),
        "setup_quality_distribution": dict(score_report.setup_quality_buckets),
        "regime_confidence_distribution": dict(score_report.regime_confidence_buckets),
        "score_bucket_outcome_metrics": outcome_bucket_report(recorded, outcomes),
        "outcome_label_validation": labels,
        "date_range_days": round(date_range_days, 2),
        "ml_readiness": readiness,
        "timeframe_data_quality": timeframe_data_quality(build_timeframes(candles_1m)),
        "historical_data_quality_summary": _historical_summary(historical),
    }


def _date_range_days(
    candles_1m: dict[str, list[Kline]], start: datetime | None, end: datetime | None
) -> float:
    if start is not None and end is not None:
        return (end - start).total_seconds() / 86400.0
    times = [c.open_time for candles in candles_1m.values() for c in candles[:1] + candles[-1:]]
    if not times:
        return 0.0
    return (max(times) - min(times)).total_seconds() / 86400.0


def _historical_summary(historical: dict[str, object] | None) -> dict[str, object]:
    if historical is None:
        return {"source": "synthetic", "eligible_symbols": None}
    return {
        "source": "historical_csv",
        "total_symbols_found": historical["total_symbols_found"],
        "eligible_symbols": historical["eligible_symbols"],
        "rejected_symbols": historical["rejected_symbols"],
        "symbols_with_gaps": historical["symbols_with_gaps"],
        "symbols_with_invalid_rows": historical["symbols_with_invalid_rows"],
    }


def _export_csv(sink: ListCandidateSink, path: Path) -> None:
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
