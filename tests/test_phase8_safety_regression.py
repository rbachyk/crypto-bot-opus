"""Phase 8 must not weaken mainnet gates, demo/mainnet separation, or isolation."""

from __future__ import annotations

import importlib

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import REQUIRED_MAINNET_ACKNOWLEDGEMENT, Settings
from crypto_trading_bot.domain.enums import Environment
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.exchange.bybit.errors import BybitAuthError
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_settings, make_valid_mainnet_settings


def test_opus_instance_defaults_unchanged() -> None:
    s = Settings(_env_file=None)
    assert s.bot_instance_id == "opus"
    assert s.order_client_id_prefix == "CBOT_OPUS"
    assert s.api_port == 8003
    assert s.dashboard_port == 8503
    assert s.public_dashboard_url == "https://crypto-bot-opus.datonum.com"


def test_mainnet_disabled_by_default() -> None:
    s = Settings(_env_file=None)
    assert s.enable_mainnet_trading is False
    assert s.mainnet_trading_allowed is False


def test_unsafe_mainnet_config_rejected() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(risk_per_trade_pct=__import__("decimal").Decimal("50"))


def test_missing_acknowledgement_rejected() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(mainnet_acknowledgement="")


def test_enable_flag_false_blocks_mainnet() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(enable_mainnet_trading=False)
    assert REQUIRED_MAINNET_ACKNOWLEDGEMENT  # constant intact


def test_demo_credentials_not_required_for_mainnet_gate() -> None:
    # A fully-gated mainnet config needs NO demo credentials.
    s = make_valid_mainnet_settings()
    assert s.mainnet_trading_allowed is True
    assert s.has_demo_credentials is False


def test_mainnet_credentials_not_required_for_demo() -> None:
    # Demo creds alone (no mainnet keys) build a demo client; mainnet stays off.
    s = make_settings(bybit_demo_api_key="dk", bybit_demo_api_secret="ds")
    assert s.has_demo_credentials is True
    assert s.mainnet_trading_allowed is False


def test_demo_client_refuses_mainnet_environment() -> None:
    s = make_valid_mainnet_settings(bybit_demo_api_key="dk", bybit_demo_api_secret="ds")
    assert s.environment == Environment.mainnet
    with pytest.raises(BybitAuthError):
        BybitDemoExecutionClient.from_settings(s)


def test_demo_secrets_not_exposed_in_safe_config() -> None:
    s = make_settings(
        bybit_demo_api_key="DEMOKEY-SECRET", bybit_demo_api_secret="DEMOSECRET-SECRET"
    )
    blob = str(s.safe_public_config())
    assert "DEMOKEY-SECRET" not in blob
    assert "DEMOSECRET-SECRET" not in blob
    # Only a boolean indicator is exposed.
    assert s.safe_public_config()["has_demo_credentials"] is True
    assert "bybit_demo_api_key" not in blob


def test_demo_secrets_not_in_repr() -> None:
    s = make_settings(bybit_demo_api_key="DEMOKEY-LEAK", bybit_demo_api_secret="DEMOSECRET-LEAK")
    assert "DEMOKEY-LEAK" not in repr(s)
    assert "DEMOSECRET-LEAK" not in str(s)


def test_foreign_prefix_ownership_rejected() -> None:
    assert owns_client_order_id("CBOT_OPUS-1", "CBOT_OPUS") is True
    assert owns_client_order_id("CBOT_CODEX-1", "CBOT_OPUS") is False
    assert owns_client_order_id("CBOT_CLAUDE-1", "CBOT_OPUS") is False


def test_strategies_do_not_import_exchange_execution() -> None:
    module = importlib.import_module("crypto_trading_bot.strategies.baseline")
    refs = repr(vars(module).keys())
    for forbidden in ("BybitDemoExecutionClient", "place_order", "BybitRestClient"):
        assert forbidden not in refs
