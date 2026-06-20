"""Standalone stale-job reaper for the research workflow (P2D).

Demotes research jobs stuck in RUNNING / CANCEL_REQUESTED whose heartbeat has expired to STALE, so
abandoned jobs (killed worker, rebooted host) no longer block a run. Research-only - it never places
an order or makes a live exchange call.

    uv run python scripts/reap_research_jobs.py --stale-after-seconds 300
"""

from __future__ import annotations

import argparse
import sys
import time

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.reaper import DEFAULT_STALE_AFTER_SECONDS
from crypto_trading_bot.research.service import ResearchWorkflowService


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Research workflow stale-job reaper (offline).")
    p.add_argument(
        "--stale-after-seconds", type=int, default=DEFAULT_STALE_AFTER_SECONDS,
        help="mark a running/cancel-requested job STALE after this many seconds without heartbeat",
    )
    p.add_argument("--interval", type=float, default=60.0, help="poll interval seconds")
    p.add_argument("--once", action="store_true", help="reap once and exit")
    args = p.parse_args(argv)

    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2
    database = Database.from_settings(settings)
    service = ResearchWorkflowService(
        database, bot_instance_id=settings.bot_instance_id, inline_jobs=True,
        stale_after_seconds=args.stale_after_seconds,
    )
    print("research reaper started (offline; Ctrl-C to stop)…", file=sys.stderr)
    try:
        while True:
            result = service.reap_stale_jobs()
            if result.reaped_job_ids:
                print(f"reaped {len(result.reaped_job_ids)} stale job(s)", file=sys.stderr)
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
