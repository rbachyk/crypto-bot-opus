"""Tests that the shipped default risk configuration is conservative for ~$100."""

from __future__ import annotations

from decimal import Decimal

from tests.conftest import make_settings


def test_default_starting_capital_is_about_100() -> None:
    settings = make_settings()
    assert settings.account_starting_capital_usd == Decimal("100")


def test_default_risk_per_trade_is_conservative() -> None:
    settings = make_settings()
    # At most 1% of equity at risk per trade.
    assert Decimal("0") < settings.risk_per_trade_pct <= Decimal("1.0")


def test_default_loss_limits_are_conservative() -> None:
    settings = make_settings()
    assert settings.max_daily_loss_pct <= Decimal("5.0")
    assert settings.max_weekly_loss_pct <= Decimal("15.0")
    assert settings.max_total_drawdown_pct <= Decimal("25.0")


def test_default_leverage_is_conservative() -> None:
    settings = make_settings()
    assert Decimal("1") <= settings.max_leverage <= Decimal("5")


def test_default_risk_passes_mainnet_safety_ceiling() -> None:
    # The default risk profile must not itself be the thing blocking mainnet;
    # only the explicit gates (ack, env, keys, ...) should block by default.
    settings = make_settings()
    assert settings._risk_safety_failures() == []
