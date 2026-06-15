"""Phase 17 (multi-pair) must not weaken safety, isolation, or portfolio-risk authority."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskManager, PortfolioState
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.safety.ownership import owns_client_order_id
from tests.conftest import make_settings, make_valid_mainnet_settings

D = Decimal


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
        make_valid_mainnet_settings(enable_mainnet_trading=False)


def test_foreign_prefix_ownership_rejected() -> None:
    assert owns_client_order_id("CBOT_OPUS-1", "CBOT_OPUS") is True
    assert owns_client_order_id("CBOT_CODEX-1", "CBOT_OPUS") is False
    assert owns_client_order_id("CBOT_CLAUDE-1", "CBOT_OPUS") is False


def test_secrets_not_exposed() -> None:
    s = make_settings(bybit_demo_api_key="SECRETK", bybit_demo_api_secret="SECRETS")
    assert "SECRETK" not in str(s.safe_public_config())


# --- multi-pair specific safety ---------------------------------------------


def test_only_ethusdt_enabled_by_default() -> None:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT", "SOLUSDT"])
    assert reg.enabled_symbols() == ["ETHUSDT"]


def test_no_symbol_allows_mainnet_by_default() -> None:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    for cfg in reg.all():
        assert TradingMode.live_mainnet not in cfg.allowed_trading_modes


def test_portfolio_risk_blocks_mainnet_for_default_symbol() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    d = mgr.evaluate(
        TradeProposal("ETHUSDT", PositionSide.long, D("100"), D("99")),
        account=AccountState.fresh(D("100")),
        trading_mode=TradingMode.live_mainnet,
    )
    assert d.approved is False and d.decision.reason.value == "symbol_mode_not_allowed"


def test_emergency_stop_blocks_every_symbol() -> None:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    mgr = PortfolioRiskManager(reg)
    state = PortfolioState(emergency_stop_active=True)
    for symbol in ("ETHUSDT", "BTCUSDT"):
        d = mgr.evaluate(
            TradeProposal(symbol, PositionSide.long, D("100"), D("99")),
            account=AccountState.fresh(D("100")),
            trading_mode=TradingMode.backtest,
            portfolio=state,
        )
        assert d.approved is False and d.decision.reason.value == "emergency_stop_active"


def test_mainnet_market_gate_still_enforced_under_portfolio() -> None:
    # If somehow invoked on mainnet without permission, the deterministic engine's
    # mainnet gate still fails through the portfolio manager.
    reg = build_symbol_registry()
    # Allow the mode at the symbol layer so we reach the engine's mainnet check.
    from dataclasses import replace

    reg.upsert(
        replace(reg.get("ETHUSDT"), allowed_trading_modes=frozenset({TradingMode.live_mainnet}))
    )
    d = PortfolioRiskManager(reg).evaluate(
        TradeProposal("ETHUSDT", PositionSide.long, D("100"), D("99")),
        account=AccountState.fresh(D("100")),
        trading_mode=TradingMode.live_mainnet,
        market=MarketConditions(is_mainnet=True, mainnet_trading_allowed=False),
    )
    assert d.approved is False
    assert d.decision.reason.value == "mainnet_safety_check_failed"
