#!/usr/bin/env python
"""Run the PAPER trading loop (simulated internal orders/fills/positions).

No real exchange orders, no Bybit private API, no credentials. Requires
DATABASE_URL (+ migrated schema) for the db source, or use a JSON fixture.

    uv run python scripts/run_paper.py --symbol ETHUSDT --timeframe 1m
    uv run python scripts/run_paper.py --source fixture --fixture-file candles.json
"""

from __future__ import annotations

from crypto_trading_bot.execution.cli import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main("paper"))
