"""Structured logging configuration using structlog.

Every log record is enriched with the ``bot_instance_id`` so operational records
from the Opus instance are never confused with the Codex/Claude instances. Logs
render as JSON by default (machine-parseable on the VPS) or as a colourised
console format for local development.
"""

from __future__ import annotations

import logging
import sys

import structlog

_configured = False


def configure_logging(
    *,
    level: str = "INFO",
    json_logs: bool = True,
    bot_instance_id: str | None = None,
) -> None:
    """Configure stdlib logging + structlog once per process.

    Safe to call multiple times; only the first call takes effect.
    """
    global _configured
    if _configured:
        return

    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level)

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    if bot_instance_id:
        structlog.contextvars.bind_contextvars(bot_instance_id=bot_instance_id)

    _configured = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger."""
    return structlog.get_logger(name)


def reset_logging_for_tests() -> None:
    """Reset configuration state so tests can reconfigure deterministically."""
    global _configured
    _configured = False
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
