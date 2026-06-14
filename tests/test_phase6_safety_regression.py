"""Phase 6 must not weaken safety, defaults, isolation, or place real orders."""

from __future__ import annotations

import importlib

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.execution.runner import TradingRunner
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_valid_mainnet_settings
from tests.execution.helpers import OneShotStrategy, long_signal, make_runner, winning_long_candles


def test_opus_instance_defaults_unchanged() -> None:
    s = Settings(_env_file=None)
    assert s.bot_instance_id == "opus"
    assert s.bot_name == "crypto-trading-bot-opus"
    assert s.order_client_id_prefix == "CBOT_OPUS"
    assert s.api_port == 8003
    assert s.dashboard_port == 8503
    assert s.public_dashboard_url == "https://crypto-bot-opus.datonum.com"


def test_mainnet_still_disabled_by_default() -> None:
    s = Settings(_env_file=None)
    assert s.enable_mainnet_trading is False
    assert s.mainnet_trading_allowed is False


def test_unsafe_mainnet_config_still_rejected() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(enable_mainnet_trading=False)


def test_foreign_prefix_ownership_still_rejected() -> None:
    assert owns_client_order_id("CBOT_OPUS-1", "CBOT_OPUS") is True
    assert owns_client_order_id("CBOT_CODEX-1", "CBOT_OPUS") is False
    assert owns_client_order_id("CBOT_CLAUDE-1", "CBOT_OPUS") is False


def test_runner_rejects_non_paper_shadow_modes() -> None:
    # Only paper/shadow are valid here; live/demo are not part of Phase 6.
    with pytest.raises(ValueError):
        TradingRunner(
            mode="live_mainnet",  # type: ignore[arg-type]
            strategy=OneShotStrategy(1, long_signal()),
            risk_engine=None,  # type: ignore[arg-type]
            recorder=None,  # type: ignore[arg-type]
            broker=None,  # type: ignore[arg-type]
        )


def test_execution_layer_has_no_exchange_or_private_api() -> None:
    for name in (
        "crypto_trading_bot.execution.runner",
        "crypto_trading_bot.execution.broker",
        "crypto_trading_bot.execution.recorder",
    ):
        module = importlib.import_module(name)
        refs = repr(vars(module).keys())
        for forbidden in ("httpx", "place_order", "bybit_private", "api_key", "OrderClient"):
            assert forbidden not in refs


def test_paper_run_needs_no_credentials(session: object) -> None:
    # A full paper run executes with no API keys / settings secrets whatsoever.
    runner = make_runner(session, RunMode.paper, strategy=OneShotStrategy(1, long_signal()))  # type: ignore[arg-type]
    result = runner.run(winning_long_candles())
    assert result.accepted == 1
