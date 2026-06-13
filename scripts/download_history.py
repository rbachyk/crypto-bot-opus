#!/usr/bin/env python
"""Download historical Bybit **public** klines and store them.

Public market data only: no API key, no orders, no trading decisions. Requires
``DATABASE_URL`` to be configured (the schema must already be migrated with
``alembic upgrade head``).

Example:

    uv run python scripts/download_history.py \
        --symbol ETHUSDT --timeframe 1m \
        --start 2026-06-01T00:00:00Z --end 2026-06-01T06:00:00Z
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.data.downloader import HistoricalKlineDownloader
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.logging_config import configure_logging, get_logger


def _parse_dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Download historical Bybit public klines.")
    parser.add_argument("--symbol", default="ETHUSDT")
    parser.add_argument("--timeframe", default="1m", choices=[t.value for t in Timeframe])
    parser.add_argument("--start", required=True, help="ISO-8601 UTC, e.g. 2026-06-01T00:00:00Z")
    parser.add_argument("--end", required=True, help="ISO-8601 UTC, e.g. 2026-06-01T06:00:00Z")
    parser.add_argument("--page-limit", type=int, default=1000)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        json_logs=settings.log_json,
        bot_instance_id=settings.bot_instance_id,
    )
    log = get_logger("download_history")

    symbol = validate_symbol(args.symbol)
    timeframe = Timeframe.from_string(args.timeframe)
    start, end = _parse_dt(args.start), _parse_dt(args.end)

    try:
        database = Database.from_settings(settings)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    client = BybitPublicMarketData(allowed_symbols={symbol})
    try:
        with database.session() as session:
            repository = MarketKlineRepository(session)
            downloader = HistoricalKlineDownloader(
                client, repository, bot_instance_id=settings.bot_instance_id
            )
            result = downloader.download(
                symbol, timeframe, start=start, end=end, page_limit=args.page_limit
            )
    finally:
        client.close()
        database.dispose()

    log.info("download_complete", **asdict(result))
    print(json.dumps(asdict(result), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
