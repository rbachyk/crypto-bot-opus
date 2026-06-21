#!/usr/bin/env python
"""Run the authenticated dashboard / read API locally (Phase 7).

Binds to 127.0.0.1 only (never expose raw ports publicly — Caddy reverse-proxies on
the VPS). Requires DATABASE_URL (+ migrated schema). Reads operational records and
exposes authenticated controls; it places no exchange orders.

    uv run python scripts/run_dashboard.py            # serves on 127.0.0.1:<DASHBOARD_PORT>
    uv run python scripts/run_dashboard.py --port 8503
"""

from __future__ import annotations

import argparse
import sys

from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.logging_config import configure_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Opus dashboard/API.")
    parser.add_argument("--host", default="127.0.0.1", help="bind host (localhost only by default)")
    parser.add_argument("--port", type=int, default=None, help="default: DASHBOARD_PORT")
    args = parser.parse_args(argv)

    settings = get_settings()
    # Configure structured logging so research worker steps (download, gates) log to stdout,
    # which Docker/Caddy capture — otherwise step failures are only visible in the job DB.
    configure_logging(level=settings.log_level, bot_instance_id=settings.bot_instance_id)
    if settings.database_url is None:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 2

    import uvicorn

    from crypto_trading_bot.dashboard.app import create_app

    # recover_interrupted: re-queue any experiment orphaned by the previous restart/redeploy.
    app = create_app(settings, recover_interrupted=True)
    uvicorn.run(app, host=args.host, port=args.port or settings.dashboard_port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
