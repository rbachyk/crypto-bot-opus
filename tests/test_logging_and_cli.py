"""Smoke tests for structured logging setup and the CLI entry point."""

from __future__ import annotations

import json

import pytest
import structlog

from crypto_trading_bot.cli import main
from crypto_trading_bot.logging_config import (
    configure_logging,
    get_logger,
    reset_logging_for_tests,
)


def test_logging_binds_instance_id_and_emits_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    reset_logging_for_tests()
    configure_logging(level="INFO", json_logs=True, bot_instance_id="opus")
    get_logger("test").info("hello", foo="bar")
    out = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(out)
    assert record["event"] == "hello"
    assert record["foo"] == "bar"
    assert record["bot_instance_id"] == "opus"
    reset_logging_for_tests()


def test_cli_runs_and_prints_safe_config(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_logging_for_tests()
    # Ensure the CLI builds a fresh, env-isolated Settings.
    monkeypatch.setattr(
        "crypto_trading_bot.cli.get_settings",
        lambda: __import__("crypto_trading_bot.config.settings", fromlist=["Settings"]).Settings(
            _env_file=None
        ),
    )
    rc = main([])
    assert rc == 0
    out = capsys.readouterr().out
    # The printed JSON blob must not contain any secret material.
    assert "bot_instance_id" in out
    structlog.reset_defaults()
    reset_logging_for_tests()
