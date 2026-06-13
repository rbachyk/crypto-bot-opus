"""Phase 2 must not weaken Phase 0/1 safety, defaults, or instance isolation."""

from __future__ import annotations

import json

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


def test_database_url_is_not_exposed_in_safe_config() -> None:
    s = make_settings(database_url="postgresql+psycopg://user:SUPERSECRET@host/db")
    blob = json.dumps(s.safe_public_config())
    assert "SUPERSECRET" not in blob
    assert "postgresql" not in blob
    # Only a boolean indicator is exposed.
    assert s.safe_public_config()["has_database_url"] is True


def test_database_url_not_leaked_in_repr() -> None:
    s = make_settings(database_url="postgresql+psycopg://user:SUPERSECRET@host/db")
    assert "SUPERSECRET" not in repr(s)
    assert "SUPERSECRET" not in str(s)
