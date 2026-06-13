#!/usr/bin/env python
"""Validate stored market data: duplicates, gaps, and staleness.

Reads klines from the database (no network) and prints a quality report. Exits
non-zero if any issue is found, so it can be used as a CI/data gate. Public data
only: no API key, no orders, no trading decisions.

Example:

    uv run python scripts/validate_market_data.py --symbol ETHUSDT --timeframe 1m
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.data.quality import assess_quality
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, Timeframe, validate_symbol


def _parse_dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate stored market data quality.")
    parser.add_argument("--symbol", default="ETHUSDT")
    parser.add_argument("--timeframe", default="1m", choices=[t.value for t in Timeframe])
    parser.add_argument("--exchange", default=Exchange.bybit.value)
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    parser.add_argument(
        "--max-intervals",
        type=float,
        default=2.0,
        help="staleness threshold in number of timeframe intervals",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()

    symbol = validate_symbol(args.symbol)
    timeframe = Timeframe.from_string(args.timeframe)
    start = _parse_dt(args.start) if args.start else None
    end = _parse_dt(args.end) if args.end else None

    try:
        database = Database.from_settings(settings)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        with database.session() as session:
            repository = MarketKlineRepository(session)
            klines = repository.get_range_domain(
                args.exchange, symbol, timeframe, start=start, end=end
            )
    finally:
        database.dispose()

    report = assess_quality(
        klines,
        timeframe=timeframe,
        now=datetime.now(UTC),
        max_intervals=args.max_intervals,
    )
    summary = {
        "symbol": symbol,
        "timeframe": timeframe.value,
        "exchange": args.exchange,
        "count": report.count,
        "first_open_time": report.first_open_time.isoformat() if report.first_open_time else None,
        "last_open_time": report.last_open_time.isoformat() if report.last_open_time else None,
        "duplicates": len(report.duplicates),
        "gaps": len(report.gaps),
        "missing_candles": sum(g.missing for g in report.gaps),
        "stale": report.stale,
        "issues": report.issues,
        "ok": report.ok,
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
