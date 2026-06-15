#!/usr/bin/env python
"""Run the baseline backtest over stored or fixture historical candles.

Backtest only: no risk engine, no paper/shadow/demo/live trading, no Bybit private
API, no order placement, mainnet disabled. Positive results do NOT prove live
profitability — this is a framework-validation baseline.

Examples:

    # From stored Phase 3 data (needs DATABASE_URL + migrated schema)
    uv run python scripts/run_backtest.py --symbol ETHUSDT --timeframe 1m

    # From a fixture file (no database required)
    uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.analytics.breakdowns import (
    breakdown_to_dict,
    by_regime,
    by_side,
    by_strategy,
)
from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.backtest.sources import klines_from_repository, load_klines_from_json
from crypto_trading_bot.backtest.walkforward import out_of_sample_report
from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from crypto_trading_bot.strategies.mean_reversion import RangeMeanReversionVWAPStrategy
from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
from crypto_trading_bot.strategies.volatility_breakout import VolatilityExpansionBreakoutStrategy


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the baseline backtest.")
    parser.add_argument("--source", choices=["db", "fixture"], default="db")
    parser.add_argument("--fixture-file", default=None)
    parser.add_argument("--symbol", default="ETHUSDT")
    parser.add_argument("--timeframe", default="1m", choices=[t.value for t in Timeframe])
    parser.add_argument("--exchange", default="bybit")
    parser.add_argument("--start", default=None, help="ISO-8601 UTC window start (db source)")
    parser.add_argument("--end", default=None, help="ISO-8601 UTC window end (db source)")
    parser.add_argument(
        "--strategy",
        choices=["ma_pullback", "vol_breakout", "trend_continuation", "mean_reversion"],
        default="ma_pullback",
        help="ma_pullback = Phase 4 baseline; vol_breakout = Phase 12; "
        "trend_continuation = Phase 13; mean_reversion = Phase 15 range challenger "
        "(all candidates DISABLED for demo/live; backtest validation only)",
    )
    parser.add_argument("--fast-period", type=int, default=10, help="ma_pullback only")
    parser.add_argument("--slow-period", type=int, default=30)
    parser.add_argument("--stop-pct", default="0.01")
    parser.add_argument("--reward-rr", default="2")
    parser.add_argument("--max-holding-bars", type=int, default=None)
    # --- explicit, configurable costs (basis points) -------------------------
    parser.add_argument("--taker-fee-bps", default="5.5")
    parser.add_argument("--maker-fee-bps", default="2")
    parser.add_argument("--spread-bps", default="2", help="full bid/ask spread in bps")
    parser.add_argument("--slippage-bps", default="2")
    parser.add_argument("--funding-bps-8h", default="0", help="funding estimate per 8h")
    # --- validation foundation -----------------------------------------------
    parser.add_argument(
        "--oos-split",
        type=float,
        default=None,
        help="chronological train fraction (e.g. 0.7) -> include in/out-of-sample report",
    )
    parser.add_argument(
        "--no-regime",
        action="store_true",
        help="disable Phase 11 regime tagging + the by_regime breakdown",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    symbol = validate_symbol(args.symbol)
    timeframe = Timeframe.from_string(args.timeframe)

    if args.source == "fixture":
        if not args.fixture_file:
            print("--fixture-file is required when --source fixture", file=sys.stderr)
            return 2
        try:
            candles = load_klines_from_json(args.fixture_file)
        except FileNotFoundError:
            print(f"Fixture file not found: {args.fixture_file}", file=sys.stderr)
            return 2
        except (ValueError, json.JSONDecodeError) as exc:
            print(f"Invalid fixture file {args.fixture_file!r}: {exc}", file=sys.stderr)
            return 2
    else:
        from crypto_trading_bot.data.repository import MarketKlineRepository
        from crypto_trading_bot.db.session import Database

        try:
            database = Database.from_settings(settings)
        except ValueError as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return 2
        try:
            with database.session() as session:
                repository = MarketKlineRepository(session)
                candles = klines_from_repository(
                    repository,
                    args.exchange,
                    symbol,
                    timeframe,
                    start=_parse_dt(args.start),
                    end=_parse_dt(args.end),
                )
        finally:
            database.dispose()

    if not candles:
        print(
            "No candles found. Download history first (scripts/download_history.py) "
            "or pass --source fixture --fixture-file ...",
            file=sys.stderr,
        )
        return 1

    def make_strategy() -> Strategy:
        if args.strategy == "vol_breakout":
            return VolatilityExpansionBreakoutStrategy()
        if args.strategy == "trend_continuation":
            return RegimeTrendContinuationStrategy()
        if args.strategy == "mean_reversion":
            return RangeMeanReversionVWAPStrategy()
        return MovingAverageTrendPullback(
            fast_period=args.fast_period,
            slow_period=args.slow_period,
            stop_pct=Decimal(args.stop_pct),
            reward_rr=Decimal(args.reward_rr),
        )

    cost_model = ConservativeCostModel.from_bps(
        taker_fee_bps=args.taker_fee_bps,
        maker_fee_bps=args.maker_fee_bps,
        spread_bps=args.spread_bps,
        slippage_bps=args.slippage_bps,
        funding_bps_per_8h=args.funding_bps_8h,
    )
    config = BacktestConfig.from_settings(settings, max_holding_bars=args.max_holding_bars)
    regime_detector = None if args.no_regime else RegimeDetector()
    result = BacktestEngine(
        make_strategy(),
        cost_model=cost_model,
        config=config,
        regime_detector=regime_detector,
    ).run(candles)

    starting_equity = config.starting_equity
    output = result.to_dict()
    output["cost_model"] = cost_model.signature()
    breakdowns = {
        "by_side": breakdown_to_dict(by_side(result.trades, starting_equity=starting_equity)),
        "by_strategy": breakdown_to_dict(
            by_strategy(result.trades, starting_equity=starting_equity)
        ),
    }
    if regime_detector is not None:
        # Regime is tagged at the decision bar (no lookahead); see strategy_contract.md.
        breakdowns["by_regime"] = breakdown_to_dict(
            by_regime(result.trades, starting_equity=starting_equity)
        )
    output["breakdowns"] = breakdowns
    if args.oos_split is not None:
        report = out_of_sample_report(
            candles, make_strategy, train_frac=args.oos_split, cost_model=cost_model, config=config
        )
        output["out_of_sample_report"] = report.to_dict()

    print(json.dumps(output, indent=2, sort_keys=True))
    gate = (
        "DISABLED for demo/live until validation gates pass"
        if args.strategy in ("vol_breakout", "trend_continuation", "mean_reversion")
        else "framework validation baseline"
    )
    print(
        f"\nNOTE: strategy '{args.strategy}' — {gate}. Net results are AFTER "
        "fees/spread/slippage/funding; they do NOT prove live profitability.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
