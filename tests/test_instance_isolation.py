"""Tests for instance isolation: bot id, order prefix, and order ownership."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.safety.ownership import (
    OrderOwnershipError,
    assert_owned_client_order_id,
    build_client_order_id,
    owns_client_order_id,
)
from tests.conftest import make_settings

INSTANCE_REQUIRED_MODES = [
    TradingMode.paper,
    TradingMode.shadow,
    TradingMode.bybit_demo,
    TradingMode.live_mainnet,
]

ORDER_PREFIX_REQUIRED_MODES = [
    TradingMode.bybit_demo,
    TradingMode.live_mainnet,
]


def _mode_kwargs(mode: TradingMode) -> dict:
    """Extra config so we isolate the field under test (mainnet gates aside)."""
    if mode == TradingMode.live_mainnet:
        from crypto_trading_bot.config.settings import REQUIRED_MAINNET_ACKNOWLEDGEMENT

        return {
            "environment": "mainnet",
            "enable_mainnet_trading": True,
            "mainnet_acknowledgement": REQUIRED_MAINNET_ACKNOWLEDGEMENT,
            "bybit_api_key": "k",
            "bybit_api_secret": "s",
            "dashboard_auth_enabled": True,
            "dashboard_auth_password": "pw",
        }
    if mode == TradingMode.bybit_demo:
        return {"dashboard_auth_enabled": True, "dashboard_auth_password": "pw"}
    return {}


@pytest.mark.parametrize("mode", INSTANCE_REQUIRED_MODES)
def test_bot_instance_id_required(mode: TradingMode) -> None:
    with pytest.raises(ValidationError) as exc:
        make_settings(trading_mode=mode, bot_instance_id="", **_mode_kwargs(mode))
    assert "BOT_INSTANCE_ID" in str(exc.value)


def test_bot_instance_id_not_required_for_backtest() -> None:
    settings = make_settings(trading_mode=TradingMode.backtest, bot_instance_id="")
    assert settings.requires_instance_isolation is False


@pytest.mark.parametrize("mode", ORDER_PREFIX_REQUIRED_MODES)
def test_order_client_id_prefix_required(mode: TradingMode) -> None:
    with pytest.raises(ValidationError) as exc:
        make_settings(trading_mode=mode, order_client_id_prefix="", **_mode_kwargs(mode))
    assert "ORDER_CLIENT_ID_PREFIX" in str(exc.value)


def test_order_prefix_not_required_for_paper() -> None:
    settings = make_settings(trading_mode=TradingMode.paper, order_client_id_prefix="")
    assert settings.requires_order_prefix is False


# --- order ownership --------------------------------------------------------


def test_ownership_accepts_opus_prefixed_ids() -> None:
    assert owns_client_order_id("CBOT_OPUS-abc123", "CBOT_OPUS") is True
    assert owns_client_order_id("CBOT_OPUS", "CBOT_OPUS") is True


@pytest.mark.parametrize(
    "foreign_id",
    ["CBOT_CODEX-abc123", "CBOT_CLAUDE-xyz", "CBOT_OPUSX-1", "OTHER-1"],
)
def test_ownership_rejects_foreign_prefixes(foreign_id: str) -> None:
    assert owns_client_order_id(foreign_id, "CBOT_OPUS") is False
    with pytest.raises(OrderOwnershipError):
        assert_owned_client_order_id(foreign_id, "CBOT_OPUS")


def test_build_client_order_id_is_owned() -> None:
    coid = build_client_order_id("CBOT_OPUS")
    assert owns_client_order_id(coid, "CBOT_OPUS") is True
    assert not owns_client_order_id(coid, "CBOT_CODEX")


def test_empty_prefix_owns_nothing() -> None:
    assert owns_client_order_id("CBOT_OPUS-1", "") is False
