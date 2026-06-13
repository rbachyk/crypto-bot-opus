"""Minimal command-line entry point for Phase 1.

Loads and validates settings, configures logging, and prints the *safe* public
config plus the current mainnet-gate status. It never places orders and never
prints secrets.
"""

from __future__ import annotations

import json
import sys

from crypto_trading_bot.config.settings import Settings, get_settings
from crypto_trading_bot.logging_config import configure_logging, get_logger


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    try:
        settings: Settings = get_settings()
    except Exception as exc:  # configuration/safety validation failed
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    configure_logging(
        level=settings.log_level,
        json_logs=settings.log_json,
        bot_instance_id=settings.bot_instance_id,
    )
    log = get_logger("cli")

    safe_config = settings.safe_public_config()
    log.info("startup", **safe_config)

    print(json.dumps(safe_config, indent=2, sort_keys=True))

    failures = settings.mainnet_gate_failures()
    if settings.mainnet_trading_allowed:
        log.warning("mainnet_trading_allowed", note="all hard gates passed")
    else:
        log.info("mainnet_trading_blocked", failures=failures)

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
