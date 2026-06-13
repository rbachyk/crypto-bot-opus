"""Phase 5 must not weaken safety, defaults, isolation, or enable mainnet."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.domain.enums import PositionSide, RejectReason
from crypto_trading_bot.risk import AccountState, MarketConditions, RiskEngine, TradeProposal
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_valid_mainnet_settings

D = Decimal


def _proposal() -> TradeProposal:
    return TradeProposal(
        symbol="ETHUSDT", side=PositionSide.long, entry_price=D("2000"), stop_loss=D("1980")
    )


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


def test_risk_engine_blocks_mainnet_when_not_allowed() -> None:
    market = MarketConditions(is_mainnet=True, mainnet_trading_allowed=False)
    decision = RiskEngine().evaluate(_proposal(), AccountState.fresh(D("100")), market=market)
    assert decision.approved is False
    assert decision.reason is RejectReason.mainnet_safety_check_failed


def test_risk_engine_default_bot_instance_id_is_opus() -> None:
    decision = RiskEngine().evaluate(_proposal(), AccountState.fresh(D("100")))
    assert decision.bot_instance_id == "opus"


def test_risk_engine_does_not_place_orders_or_use_credentials() -> None:
    # The risk engine is pure: no exchange/order/credentials attributes anywhere.
    import crypto_trading_bot.risk.engine as engine_module

    refs = repr(vars(engine_module).keys())
    for forbidden in ("place_order", "OrderClient", "httpx", "api_key", "bybit_private"):
        assert forbidden not in refs
