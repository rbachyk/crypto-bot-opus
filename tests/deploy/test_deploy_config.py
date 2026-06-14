"""Deployment configuration safety (settings-level) + presence of deploy files."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.domain.enums import Environment, TradingMode
from tests.conftest import make_settings

_ROOT = Path(__file__).resolve().parents[2]


def test_deployment_files_present() -> None:
    for name in ("Dockerfile", "docker-compose.yml", ".dockerignore", ".env.opus.example"):
        assert (_ROOT / name).exists(), name


def test_demo_deployment_requires_dashboard_auth() -> None:
    # A demo (VPS-style) deployment must fail if dashboard auth is disabled.
    with pytest.raises(ValidationError):
        make_settings(environment=Environment.demo, dashboard_auth_enabled=False)


def test_demo_deployment_with_auth_is_valid() -> None:
    s = make_settings(
        environment=Environment.demo,
        trading_mode=TradingMode.bybit_demo,
        dashboard_auth_enabled=True,
        dashboard_auth_password="x",
    )
    assert s.requires_dashboard_auth is True
    assert s.mainnet_trading_allowed is False


def test_mainnet_disabled_by_default_in_deployment() -> None:
    s = Settings(_env_file=None)
    assert s.enable_mainnet_trading is False
    assert s.mainnet_trading_allowed is False


def test_public_dashboard_url_is_safe_to_show() -> None:
    cfg = make_settings().safe_public_config()
    assert cfg["public_dashboard_url"] == "https://crypto-bot-opus.datonum.com"
    # And no secret-bearing keys are present in the safe config.
    for key in ("bybit_api_key", "bybit_demo_api_key", "dashboard_auth_password", "database_url"):
        assert key not in cfg
