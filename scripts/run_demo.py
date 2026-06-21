"""Run the Bybit **demo** trading loop — strategy → risk → real demo orders.

Streams recent klines, and on each newly-closed candle runs one strategy → risk → demo-order
cycle (regime-gated, like the backtests), reconciling against the exchange. **Dry-run by
default** (`--no-place`): it records the decisions but places no orders until you pass `--place`.

    uv run python scripts/run_demo.py --symbol ETHUSDT --timeframe 5m            # dry run
    uv run python scripts/run_demo.py --symbol ETHUSDT --timeframe 5m --place    # real demo orders

Demo only (refuses a mainnet environment); the deterministic risk engine is the sole entry
authority, and only a validated strategy should ever be run here.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime, timedelta

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.data.carry_fetch import fetch_all_klines
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.execution.demo_session import DemoTradingSession
from crypto_trading_bot.strategies.regime_gating import build_regime_gated_strategy


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Bybit demo trading loop (dry-run by default).")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--timeframe", default="5m", choices=[t.value for t in Timeframe])
    p.add_argument("--strategy", default="regime_trend_continuation")
    p.add_argument("--detector", default="base", help="regime-detector approach")
    p.add_argument("--poll-seconds", type=float, default=30.0)
    p.add_argument("--max-steps", type=int, default=0, help="0 = run until Ctrl-C")
    p.add_argument("--lookback", type=int, default=400, help="candles of history per step")
    p.add_argument(
        "--place",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="actually place demo orders (default: dry-run, records decisions only)",
    )
    args = p.parse_args(argv)

    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2
    # Demo master switch (P2P): refuse --place unless demo is explicitly enabled (off by default).
    if args.place and not settings.enable_demo_trading:
        print(
            "Refusing --place: ENABLE_DEMO_TRADING is not true. Demo is disabled by default; set "
            "ENABLE_DEMO_TRADING=true to place real demo orders, or drop --place for a dry run.",
            file=sys.stderr,
        )
        return 2

    symbol = validate_symbol(args.symbol)
    tf = Timeframe.from_string(args.timeframe)
    strategy = build_regime_gated_strategy(args.strategy, {}, detector=args.detector)
    public = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
    database = Database.from_settings(settings)

    def latest_history() -> list:
        start = datetime.now(UTC) - timedelta(milliseconds=tf.milliseconds * (args.lookback + 2))
        return fetch_all_klines(public, symbol, tf, start=start, end=datetime.now(UTC))

    print(
        f"Demo loop: {symbol} {tf.value} strategy={args.strategy} detector={args.detector} "
        f"place={'YES' if args.place else 'dry-run'} (Ctrl-C to stop)…",
        file=sys.stderr,
    )
    last_close: datetime | None = None
    steps = 0
    try:
        with DemoTradingSession(
            database, settings, symbol=symbol, strategy=strategy, place=args.place
        ) as run:
            while args.max_steps == 0 or steps < args.max_steps:
                history = latest_history()
                if history and history[-1].close_time != last_close:
                    last_close = history[-1].close_time
                    result = run.step(history)
                    rec = run.reconcile()
                    steps += 1
                    print(
                        f"[{datetime.now(UTC):%H:%M:%S}] step {steps}: {result.action} "
                        f"({result.reason}); exchange: {rec.detail}",
                        file=sys.stderr,
                    )
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
    finally:
        public.close()
        database.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
