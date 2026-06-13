"""Phase 3 must not weaken safety, defaults, isolation, or require credentials."""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_valid_mainnet_settings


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


def test_public_market_data_needs_no_settings_or_keys() -> None:
    # Settings with NO exchange credentials must still allow public data ingestion.
    s = Settings(_env_file=None)
    assert s.safe_public_config()["has_exchange_credentials"] is False

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "retCode": 0,
                "result": {
                    "list": [
                        ["0", "2500", "2510", "2490", "2505", "1", "2500"],
                    ]
                },
            },
        )

    adapter = BybitPublicMarketData(http=httpx.Client(transport=httpx.MockTransport(handler)))
    klines = adapter.fetch_klines("ETHUSDT", "1m")
    assert len(klines) == 1
