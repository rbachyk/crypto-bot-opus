"""Tests for dashboard/security configuration validation and secret hygiene."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from crypto_trading_bot.domain.enums import Environment, TradingMode
from tests.conftest import make_settings, make_valid_mainnet_settings


def test_dashboard_auth_required_for_demo_environment() -> None:
    with pytest.raises(ValidationError) as exc:
        make_settings(environment=Environment.demo, dashboard_auth_enabled=False)
    assert "DASHBOARD_AUTH_ENABLED" in str(exc.value)


def test_dashboard_auth_required_for_bybit_demo_mode() -> None:
    with pytest.raises(ValidationError):
        make_settings(trading_mode=TradingMode.bybit_demo, dashboard_auth_enabled=False)


def test_dashboard_auth_enabled_requires_credentials() -> None:
    with pytest.raises(ValidationError) as exc:
        make_settings(
            trading_mode=TradingMode.bybit_demo,
            dashboard_auth_enabled=True,
            dashboard_auth_password=None,
            dashboard_auth_password_hash=None,
        )
    assert "DASHBOARD_AUTH_PASSWORD" in str(exc.value)


def test_password_hash_satisfies_credential_requirement() -> None:
    settings = make_settings(
        trading_mode=TradingMode.bybit_demo,
        dashboard_auth_enabled=True,
        dashboard_auth_password=None,
        dashboard_auth_password_hash="$2y$10$abcdefg",
    )
    assert settings.requires_dashboard_auth is True


def test_paper_mode_does_not_force_dashboard_auth() -> None:
    settings = make_settings(trading_mode=TradingMode.paper, dashboard_auth_enabled=False)
    assert settings.requires_dashboard_auth is False


# --- secret hygiene ---------------------------------------------------------


def test_safe_public_config_hides_secrets() -> None:
    settings = make_valid_mainnet_settings(
        bybit_api_key="SUPER-SECRET-KEY",
        bybit_api_secret="SUPER-SECRET-SECRET",
        dashboard_auth_password="SUPER-SECRET-PASSWORD",
    )
    blob = json.dumps(settings.safe_public_config())

    for secret in ("SUPER-SECRET-KEY", "SUPER-SECRET-SECRET", "SUPER-SECRET-PASSWORD"):
        assert secret not in blob

    # The acknowledgement phrase is also treated as sensitive.
    assert "I understand this can lose real money" not in blob

    # But booleans about whether things are configured are exposed.
    config = settings.safe_public_config()
    assert config["has_exchange_credentials"] is True
    assert config["dashboard_auth_configured"] is True


def test_repr_does_not_leak_secret_values() -> None:
    settings = make_valid_mainnet_settings(dashboard_auth_password="LEAKY-PASSWORD")
    assert "LEAKY-PASSWORD" not in repr(settings)
    assert "LEAKY-PASSWORD" not in str(settings)
