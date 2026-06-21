"""Standalone research-workflow worker (P2C).

Polls the DB for QUEUED research workflow jobs and executes them off the dashboard process. Use this
when the dashboard is deployed without its in-process worker thread. Research-only - it never places
an order or makes a live exchange call.

    uv run python scripts/run_research_worker.py --interval 2
"""

from __future__ import annotations

import argparse
import sys
import time

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.logging_config import configure_logging
from crypto_trading_bot.research.service import ResearchWorkflowService


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Research workflow background worker (offline).")
    p.add_argument("--interval", type=float, default=2.0, help="poll interval seconds")
    p.add_argument("--once", action="store_true", help="process the current queue once and exit")
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(level=settings.log_level, bot_instance_id=settings.bot_instance_id)
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2
    database = Database.from_settings(settings)
    service = ResearchWorkflowService(
        database, bot_instance_id=settings.bot_instance_id, inline_jobs=True
    )
    print("research worker started (offline; Ctrl-C to stop)…", file=sys.stderr)
    try:
        while True:
            done = service.executor.poll_db()
            if done:
                print(f"processed {done} job(s)", file=sys.stderr)
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nstopped.", file=sys.stderr)
        return 0
    finally:
        database.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
