"""Run the live market-data collector — stream Bybit public klines into the DB.

Connects to the Bybit **public** WebSocket (no API key) and persists every confirmed candle for
the requested symbols/timeframes, keeping the dashboard's market data fresh. Places no orders.

    uv run python scripts/run_collector.py --symbols ETHUSDT,BTCUSDT --timeframes 1m,5m,1h
"""

from __future__ import annotations

import argparse
import sys

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.data.live_collector import LiveDataCollector
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Live Bybit public WS market-data collector.")
    p.add_argument("--symbols", default="ETHUSDT")
    p.add_argument("--timeframes", default="1m,5m,15m,1h")
    p.add_argument("--category", default="linear", choices=["linear", "spot", "inverse"])
    args = p.parse_args(argv)

    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2

    symbols = [validate_symbol(s) for s in args.symbols.split(",") if s.strip()]
    timeframes = [Timeframe.from_string(t) for t in args.timeframes.split(",") if t.strip()]
    subscriptions = [(sym, tf) for sym in symbols for tf in timeframes]

    database = Database.from_settings(settings)
    collector = LiveDataCollector(database, settings, category=args.category)
    print(
        f"Streaming {len(subscriptions)} subscriptions from {collector.ws.url} "
        f"(Ctrl-C to stop)…",
        file=sys.stderr,
    )
    try:
        collector.run(subscriptions)
    except KeyboardInterrupt:
        print(f"\nStopped. Persisted {collector.persisted} confirmed klines.", file=sys.stderr)
    finally:
        database.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
