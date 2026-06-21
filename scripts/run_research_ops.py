"""Research worker + reaper supervisor for real dashboard-controlled runs (P2F).

Runs the background worker (drains QUEUED jobs) and the stale-job reaper together in one process, so
an operator can support a long 50-symbol historical run with a single command. Research-only: it
never places an order or makes a live exchange call.

    uv run python scripts/run_research_ops.py                 # supervise until Ctrl-C
    uv run python scripts/run_research_ops.py --once          # one worker poll + one reap, exit

The heavy lifting is in :func:`run_ops_once` / :func:`supervise` so the loop is unit-testable.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from collections.abc import Callable

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.logging_config import configure_logging
from crypto_trading_bot.research.service import ResearchWorkflowService

DEFAULT_REAPER_INTERVAL_SECONDS = 60
DEFAULT_STALE_AFTER_SECONDS = 300
DEFAULT_WORKER_POLL_INTERVAL_SECONDS = 2


def run_ops_once(service: ResearchWorkflowService) -> dict[str, object]:
    """One worker drain + one reaper cycle. No exchange calls. Returns a small status dict."""
    processed = service.executor.poll_db()
    reaped = service.reap_stale_jobs()
    return {
        "worker_jobs_processed": processed,
        "reaped_stale_jobs": len(reaped.reaped_job_ids),
        "stale_jobs_count": reaped.stale_jobs_count,
    }


def supervise(
    service: ResearchWorkflowService,
    *,
    reaper_interval_seconds: float,
    worker_poll_interval_seconds: float,
    stop_event: threading.Event,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[[str], None] = lambda m: None,
) -> None:
    """Poll the worker every cycle, reap on the configured interval, until ``stop_event`` is set."""
    last_reap = clock() - reaper_interval_seconds  # reap on the first iteration
    while not stop_event.is_set():
        processed = service.executor.poll_db()
        if processed:
            log(f"worker processed {processed} job(s)")
        now = clock()
        if now - last_reap >= reaper_interval_seconds:
            result = service.reap_stale_jobs()
            last_reap = now
            if result.reaped_job_ids:
                log(f"reaper marked {len(result.reaped_job_ids)} job(s) stale")
        sleep(worker_poll_interval_seconds)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Research worker + reaper supervisor (offline).")
    p.add_argument("--reaper-interval-seconds", type=float, default=DEFAULT_REAPER_INTERVAL_SECONDS)
    p.add_argument("--stale-after-seconds", type=int, default=DEFAULT_STALE_AFTER_SECONDS)
    p.add_argument(
        "--worker-poll-interval-seconds", type=float,
        default=DEFAULT_WORKER_POLL_INTERVAL_SECONDS,
    )
    p.add_argument("--once", action="store_true", help="one worker poll + one reap, then exit")
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(level=settings.log_level, bot_instance_id=settings.bot_instance_id)
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2
    database = Database.from_settings(settings)
    service = ResearchWorkflowService(
        database, bot_instance_id=settings.bot_instance_id, inline_jobs=True,
        stale_after_seconds=args.stale_after_seconds,
    )
    try:
        if args.once:
            print(run_ops_once(service), file=sys.stderr)
            return 0
        print("research ops supervisor started (offline; Ctrl-C to stop)…", file=sys.stderr)
        stop = threading.Event()
        try:
            supervise(
                service,
                reaper_interval_seconds=args.reaper_interval_seconds,
                worker_poll_interval_seconds=args.worker_poll_interval_seconds,
                stop_event=stop,
                log=lambda m: print(m, file=sys.stderr),
            )
        except KeyboardInterrupt:
            stop.set()
            print("\nstopped.", file=sys.stderr)
        return 0
    finally:
        database.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
