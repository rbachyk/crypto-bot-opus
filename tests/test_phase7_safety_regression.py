"""Phase 7 must not weaken safety, defaults, isolation, or expose secrets."""

from __future__ import annotations

import importlib

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_settings, make_valid_mainnet_settings


def test_opus_instance_defaults_unchanged() -> None:
    s = Settings(_env_file=None)
    assert s.bot_instance_id == "opus"
    assert s.bot_name == "crypto-trading-bot-opus"
    assert s.order_client_id_prefix == "CBOT_OPUS"
    assert s.api_port == 8003
    assert s.dashboard_port == 8503
    assert s.public_dashboard_url == "https://crypto-bot-opus.datonum.com"


def test_market_scope_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.exchange == "bybit"
    assert s.default_symbol == "ETHUSDT"
    assert s.symbols == ["ETHUSDT"]
    cfg = s.safe_public_config()
    assert cfg["exchange"] == "bybit"
    assert cfg["symbols"] == ["ETHUSDT"]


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


def test_safe_config_still_hides_secrets() -> None:
    s = make_settings(
        bybit_api_key="SECRETKEY",
        bybit_api_secret="SECRETSECRET",
        dashboard_auth_password="SECRETPW",
    )
    blob = str(s.safe_public_config())
    for secret in ("SECRETKEY", "SECRETSECRET", "SECRETPW"):
        assert secret not in blob


def test_dashboard_layer_has_no_exchange_or_order_placement() -> None:
    for name in (
        "crypto_trading_bot.dashboard.app",
        "crypto_trading_bot.dashboard.service",
        "crypto_trading_bot.dashboard.performance",
    ):
        module = importlib.import_module(name)
        refs = repr(vars(module).keys())
        for forbidden in ("place_order", "bybit_private", "OrderClient", "BybitPublicMarketData"):
            assert forbidden not in refs
