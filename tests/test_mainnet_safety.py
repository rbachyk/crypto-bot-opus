"""Tests for the mainnet hard-gate safety rules."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import REQUIRED_MAINNET_ACKNOWLEDGEMENT
from crypto_trading_bot.domain.enums import Environment, TradingMode
from tests.conftest import make_settings, make_valid_mainnet_settings


def test_mainnet_trading_disabled_by_default() -> None:
    settings = make_settings()
    assert settings.enable_mainnet_trading is False
    assert settings.mainnet_trading_allowed is False
    assert settings.mainnet_gate_failures()  # non-empty


def test_default_construction_does_not_enable_mainnet() -> None:
    # A bare Settings() (no env) must be a safe, non-mainnet configuration.
    from crypto_trading_bot.config.settings import Settings

    settings = Settings(_env_file=None)
    assert settings.environment == Environment.development
    assert settings.trading_mode == TradingMode.paper
    assert settings.mainnet_trading_allowed is False


def test_valid_mainnet_config_is_accepted() -> None:
    settings = make_valid_mainnet_settings()
    assert settings.mainnet_gate_failures() == []
    assert settings.mainnet_trading_allowed is True


def test_missing_mainnet_acknowledgement_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        make_valid_mainnet_settings(mainnet_acknowledgement="")
    assert "MAINNET_ACKNOWLEDGEMENT" in str(exc.value)


def test_wrong_mainnet_acknowledgement_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_valid_mainnet_settings(mainnet_acknowledgement="yes whatever")


def test_unsafe_mainnet_risk_is_rejected() -> None:
    # Aggressive per-trade risk must fail the hard gate even with everything else set.
    with pytest.raises(ValidationError) as exc:
        make_valid_mainnet_settings(risk_per_trade_pct=Decimal("50"))
    assert "RISK_PER_TRADE_PCT" in str(exc.value)


def test_unsafe_mainnet_leverage_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        make_valid_mainnet_settings(max_leverage=Decimal("100"))
    assert "MAX_LEVERAGE" in str(exc.value)


def test_mainnet_without_enable_flag_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        make_valid_mainnet_settings(enable_mainnet_trading=False)
    assert "ENABLE_MAINNET_TRADING" in str(exc.value)


def test_mainnet_without_api_keys_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        make_valid_mainnet_settings(bybit_api_key=None, bybit_api_secret=None)
    assert "API key" in str(exc.value)


def test_enable_flag_without_full_gates_is_rejected() -> None:
    # Merely flipping ENABLE_MAINNET_TRADING in a non-mainnet context must fail.
    with pytest.raises(ValidationError):
        make_settings(enable_mainnet_trading=True)


def test_acknowledgement_constant_is_exact() -> None:
    assert REQUIRED_MAINNET_ACKNOWLEDGEMENT == "I understand this can lose real money"
