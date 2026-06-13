"""Shared test fixtures and factories.

The factories build :class:`Settings` in isolation from the developer's real
``.env`` / OS environment by passing ``_env_file=None`` and explicit keyword
arguments (init kwargs have the highest priority in pydantic-settings).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from crypto_trading_bot.config.settings import REQUIRED_MAINNET_ACKNOWLEDGEMENT, Settings
from crypto_trading_bot.domain.enums import Environment, TradingMode


def make_settings(**overrides: Any) -> Settings:
    """Build a Settings instance with safe defaults, isolated from the env."""
    base: dict[str, Any] = {
        "environment": Environment.development,
        "trading_mode": TradingMode.paper,
        "bot_instance_id": "opus",
        "order_client_id_prefix": "CBOT_OPUS",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def make_valid_mainnet_settings(**overrides: Any) -> Settings:
    """Build a Settings instance that passes every mainnet hard gate."""
    base: dict[str, Any] = {
        "environment": Environment.mainnet,
        "trading_mode": TradingMode.live_mainnet,
        "enable_mainnet_trading": True,
        "mainnet_acknowledgement": REQUIRED_MAINNET_ACKNOWLEDGEMENT,
        "bybit_api_key": "key-not-a-real-secret",
        "bybit_api_secret": "secret-not-real",
        "dashboard_auth_enabled": True,
        "dashboard_auth_username": "admin",
        "dashboard_auth_password": "dashboard-secret",
    }
    base.update(overrides)
    return make_settings(**base)


@pytest.fixture()
def settings_factory() -> Callable[..., Settings]:
    return make_settings
