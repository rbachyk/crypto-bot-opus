"""Run Gate A automatically for every strategy and store the results (Phase 17+).

Offline research job: downloads (optional) historical ETHUSDT klines, backtests each
strategy over the full window **and** on a chronological out-of-sample split with
conservative costs, evaluates Gate A (``backtest/gate_a.py``), and persists one
``gate_a_reports`` row per strategy plus a printed overall summary. The dashboard reads
these rows read-only (``GET /gate-a``).

This is **evidence, not authorization**: a passing row does **not** enable any strategy
for paper/demo/live (promotion stays a manual ``validation_status`` change). It never
places orders and never touches mainnet.

Candle source: either the DB (downloading from Bybit if asked) **or** local OHLCV CSV
file(s) — e.g. a Bybit history export. CSV runs need no exchange access.

Examples:

    # Download into the DB and run (default), then view at GET /gate-a:
    uv run python scripts/run_gate_a.py --symbol ETHUSDT --timeframe 1h --start 2020-01-01T00:00:00Z

    # Backtest local CSV files (1m since 2021); store results for the dashboard:
    uv run python scripts/run_gate_a.py --symbol ETHUSDT --timeframe 1m \
        --csv-file data/ETHUSDT_1m_*.csv

    # Quick CSV run without any database (just print the summary):
    uv run python scripts/run_gate_a.py --symbol ETHUSDT --timeframe 1m \
        --csv-file data/ETHUSDT_1m.csv --no-store
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.breakdowns import breakdown_to_dict, by_regime, by_side
from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.gate_a import GateACriteria, evaluate_gate_a
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.backtest.sources import klines_from_repository, load_klines_from_csv
from crypto_trading_bot.backtest.walkforward import out_of_sample_report
from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.data.downloader import HistoricalKlineDownloader
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.repositories import GateAReportRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Kline, Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from crypto_trading_bot.strategies.mean_reversion import RangeMeanReversionVWAPStrategy
from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
from crypto_trading_bot.strategies.volatility_breakout import VolatilityExpansionBreakoutStrategy

# name -> factory (a fresh, deterministic strategy each call).
_STRATEGIES: dict[str, Callable[[], Strategy]] = {
    "ma_pullback": MovingAverageTrendPullback,
    "vol_breakout": VolatilityExpansionBreakoutStrategy,
    "trend_continuation": RegimeTrendContinuationStrategy,
    "mean_reversion": RangeMeanReversionVWAPStrategy,
}


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run Gate A for all strategies and store results.")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--timeframe", default="1h", choices=[t.value for t in Timeframe])
    p.add_argument("--exchange", default="bybit")
    p.add_argument("--start", default="2020-01-01T00:00:00Z", help="ISO-8601 UTC (db source)")
    p.add_argument("--end", default=None, help="ISO-8601 UTC (default: now; db source)")
    p.add_argument(
        "--csv-file",
        nargs="+",
        default=None,
        help="one or more OHLCV CSV files (.csv/.csv.gz) to backtest instead of the DB; "
        "use with --symbol/--timeframe (e.g. --csv-file data/ETHUSDT_1m_*.csv --timeframe 1m)",
    )
    p.add_argument("--oos-split", type=float, default=0.7, help="train fraction (rest = OOS)")
    p.add_argument("--download", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument(
        "--store",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="persist results to the DB (needs DATABASE_URL) so the dashboard shows them; "
        "--no-store just prints the summary (no DB required, handy for CSV runs)",
    )
    p.add_argument("--max-holding-bars", type=int, default=None)
    # conservative cost assumptions (bps)
    p.add_argument("--taker-fee-bps", default="5.5")
    p.add_argument("--spread-bps", default="2")
    p.add_argument("--slippage-bps", default="2")
    p.add_argument("--funding-bps-8h", default="1")
    # Gate A thresholds
    p.add_argument("--min-oos-trades", type=int, default=30)
    p.add_argument("--min-oos-profit-factor", default="1.1")
    p.add_argument("--max-oos-drawdown-pct", default="35")
    return p


def _evaluate_strategy(
    factory: Callable[[], Strategy],
    candles: list[Kline],
    *,
    cost_model: ConservativeCostModel,
    config: BacktestConfig,
    criteria: GateACriteria,
    oos_split: float,
) -> tuple[dict[str, object], dict[str, object]]:
    """Backtest one strategy (full window + OOS split) and evaluate Gate A.

    Pure — no DB. Returns ``(db_fields, summary_row)``.
    """
    full = out_of_sample_report(
        candles, factory, train_frac=oos_split, cost_model=cost_model, config=config
    )
    in_m, oos_m = full.in_sample.metrics, full.out_of_sample.metrics
    whole = BacktestEngine(
        factory(), cost_model=cost_model, config=config, regime_detector=RegimeDetector()
    ).run(candles)
    wm = whole.metrics
    evaluation = evaluate_gate_a(oos_m, criteria=criteria)
    report = {
        "gate_a": evaluation.to_dict(),
        "criteria": {
            "min_oos_trades": criteria.min_oos_trades,
            "min_oos_profit_factor": str(criteria.min_oos_profit_factor),
            "max_oos_drawdown_pct": str(criteria.max_oos_drawdown_pct),
        },
        "cost_model": cost_model.signature(),
        "full_window": wm.to_dict(),
        "in_sample": in_m.to_dict(),
        "out_of_sample": oos_m.to_dict(),
        "split": {
            "train_candles": full.train_candles,
            "test_candles": full.test_candles,
            "split_time": full.split_time,
        },
        "breakdowns": {
            "by_regime": breakdown_to_dict(
                by_regime(whole.trades, starting_equity=config.starting_equity)
            ),
            "by_side": breakdown_to_dict(
                by_side(whole.trades, starting_equity=config.starting_equity)
            ),
        },
    }
    db_fields: dict[str, object] = {
        "strategy_name": whole.strategy_name,
        "strategy_version": whole.strategy_version,
        "config_version": whole.config_version,
        "trade_count": wm.trade_count,
        "net_profit": wm.net_profit,
        "expectancy_r": wm.expectancy_r,
        "profit_factor": wm.profit_factor,
        "max_drawdown_pct": wm.max_drawdown_pct,
        "oos_trade_count": oos_m.trade_count,
        "oos_net_profit": oos_m.net_profit,
        "oos_expectancy_r": oos_m.expectancy_r,
        "oos_profit_factor": oos_m.profit_factor,
        "oos_max_drawdown_pct": oos_m.max_drawdown_pct,
        "passed": evaluation.passed,
        "report": report,
    }
    summary_row = {
        "strategy": whole.strategy_name,
        "passed": evaluation.passed,
        "oos_trades": oos_m.trade_count,
        "oos_net": str(oos_m.net_profit),
        "oos_pf": str(oos_m.profit_factor),
        "failed": evaluation.failed_reasons,
    }
    return db_fields, summary_row


def _load_candles(
    args: argparse.Namespace, settings: Any, symbol: str, timeframe: Timeframe
) -> list[Kline]:
    """Resolve candles from CSV file(s) or from the DB (downloading first if asked)."""
    if args.csv_file:
        candles = load_klines_from_csv(
            args.csv_file, symbol=symbol, timeframe=timeframe, exchange=args.exchange
        )
        print(
            f"loaded {len(candles)} candles from {len(args.csv_file)} CSV file(s)", file=sys.stderr
        )
        return candles

    database = Database.from_settings(settings)
    try:
        start, end = _parse_dt(args.start), _parse_dt(args.end) or datetime.now(UTC)
        if args.download:
            client = BybitPublicMarketData(allowed_symbols={symbol})
            try:
                with database.session() as session:
                    dl = HistoricalKlineDownloader(
                        client,
                        MarketKlineRepository(session),
                        bot_instance_id=settings.bot_instance_id,
                    )
                    res = dl.download(symbol, timeframe, start=start, end=end)
                print(f"downloaded: stored={res.stored} fetched={res.fetched}", file=sys.stderr)
            finally:
                client.close()
        with database.session() as session:
            return klines_from_repository(
                MarketKlineRepository(session),
                args.exchange,
                symbol,
                timeframe,
                start=start,
                end=end,
            )
    finally:
        database.dispose()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    symbol = validate_symbol(args.symbol)
    timeframe = Timeframe.from_string(args.timeframe)

    cost_model = ConservativeCostModel.from_bps(
        taker_fee_bps=args.taker_fee_bps,
        spread_bps=args.spread_bps,
        slippage_bps=args.slippage_bps,
        funding_bps_per_8h=args.funding_bps_8h,
    )
    config = BacktestConfig.from_settings(settings, max_holding_bars=args.max_holding_bars)
    criteria = GateACriteria(
        min_oos_trades=args.min_oos_trades,
        min_oos_profit_factor=Decimal(args.min_oos_profit_factor),
        max_oos_drawdown_pct=Decimal(args.max_oos_drawdown_pct),
    )
    run_id = new_id()

    try:
        candles = _load_candles(args, settings, symbol, timeframe)
    except ValueError as exc:
        print(f"Could not load candles: {exc}", file=sys.stderr)
        return 2
    if len(candles) < 100:
        print(
            f"Only {len(candles)} candles — provide more data (--csv-file or --download).",
            file=sys.stderr,
        )
        return 1

    results = [
        _evaluate_strategy(
            f,
            candles,
            cost_model=cost_model,
            config=config,
            criteria=criteria,
            oos_split=args.oos_split,
        )
        for f in _STRATEGIES.values()
    ]
    summary_rows = [summary for _db, summary in results]

    if args.store:
        try:
            database = Database.from_settings(settings)
        except ValueError as exc:
            print(f"Configuration error (use --no-store to skip the DB): {exc}", file=sys.stderr)
            return 2
        try:
            with database.session() as session:
                reports = GateAReportRepository(session)
                for db_fields, _summary in results:
                    reports.create(
                        bot_instance_id=settings.bot_instance_id,
                        run_id=run_id,
                        symbol=symbol,
                        timeframe=timeframe.value,
                        window_start=candles[0].open_time,
                        window_end=candles[-1].open_time,
                        **db_fields,
                    )
                session.commit()
        finally:
            database.dispose()

    passed_count = sum(1 for r in summary_rows if r["passed"])
    print(
        json.dumps(
            {
                "run_id": run_id if args.store else None,
                "stored": args.store,
                "symbol": symbol,
                "timeframe": timeframe.value,
                "candles": len(candles),
                "window": [candles[0].open_time.isoformat(), candles[-1].open_time.isoformat()],
                "strategies": summary_rows,
                "overall": {"passed": passed_count, "total": len(summary_rows)},
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )
    print(
        "\nNOTE: Gate A is research EVIDENCE, not authorization. A pass does NOT enable any "
        "strategy for paper/demo/live; promotion is a manual validation_status change after "
        "human review. View on the dashboard: GET /gate-a.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
