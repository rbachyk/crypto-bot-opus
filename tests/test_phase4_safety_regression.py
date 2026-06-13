"""Phase 4 must not weaken safety, defaults, isolation, or require credentials.

Also asserts the backtest layer places no orders and needs no exchange/private API.
"""

from __future__ import annotations

import importlib
from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.safety.ownership import owns_client_order_id
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline, make_valid_mainnet_settings

MIN = 60_000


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


def test_backtest_needs_no_credentials_or_database() -> None:
    # A full backtest runs purely from in-memory candles — no settings, keys, or DB.
    candles = [
        make_kline(
            open_ms=i * MIN,
            open=str(100 + i),
            high=str(105 + i),
            low=str(95 + i),
            close=str(100 + i),
        )
        for i in range(8)
    ]
    result = BacktestEngine(
        MovingAverageTrendPullback(fast_period=2, slow_period=4),
        config=BacktestConfig(starting_equity=Decimal("100")),
    ).run(candles)
    assert result.candle_count == 8


def test_backtest_layer_does_not_import_execution_or_private_api() -> None:
    # Static guarantee: the backtest/strategy/analytics packages must not depend on
    # any order-placement / private-exchange module (none exist in Phase 4 anyway).
    for module_name in (
        "crypto_trading_bot.backtest.engine",
        "crypto_trading_bot.strategies.baseline",
        "crypto_trading_bot.analytics.metrics",
    ):
        module = importlib.import_module(module_name)
        source_refs = repr(vars(module).keys())
        for forbidden in ("place_order", "OrderClient", "private", "bybit_private"):
            assert forbidden not in source_refs
