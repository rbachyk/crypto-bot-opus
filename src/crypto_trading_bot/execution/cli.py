"""Shared CLI for the paper/shadow runners (used by scripts/run_paper|shadow.py).

Loads candles from stored Phase 3 data or a JSON fixture, runs the chosen mode, and
prints the run summary. **No real orders, no private API, no credentials.**
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from crypto_trading_bot.backtest.sources import klines_from_repository, load_klines_from_json
from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.execution.session import run_trading_session


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_parser(mode: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"Run the {mode} trading loop (simulated).")
    parser.add_argument("--source", choices=["db", "fixture"], default="db")
    parser.add_argument("--fixture-file", default=None)
    parser.add_argument("--symbol", default="ETHUSDT")
    parser.add_argument("--timeframe", default="5m", choices=[t.value for t in Timeframe])
    parser.add_argument("--exchange", default="bybit")
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    parser.add_argument("--max-holding-bars", type=int, default=None)
    return parser


def main(mode: str, argv: list[str] | None = None) -> int:
    run_mode = RunMode(mode)
    args = build_parser(mode).parse_args(argv)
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
                repo = MarketKlineRepository(session)
                candles = klines_from_repository(
                    repo,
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

    result = run_trading_session(
        mode=run_mode,
        candles=candles,
        settings=settings,
        max_holding_bars=args.max_holding_bars,
    )
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    print(
        f"\nNOTE: {mode} mode is SIMULATED — no real orders, no exchange, no private "
        "API. Results do NOT prove live profitability.",
        file=sys.stderr,
    )
    return 0
