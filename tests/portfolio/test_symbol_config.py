"""Symbol configuration foundation (Phase 17)."""

from __future__ import annotations

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.portfolio.symbol_config import (
    SymbolConfig,
    build_symbol_registry,
    build_symbol_registry_from_settings,
)
from tests.conftest import make_settings


def test_default_registry_enables_only_ethusdt() -> None:
    reg = build_symbol_registry(default_symbol="ETHUSDT", symbols=["ETHUSDT", "BTCUSDT", "SOLUSDT"])
    assert reg.enabled_symbols() == ["ETHUSDT"]
    assert reg.get("ETHUSDT").enabled is True
    assert reg.get("BTCUSDT").enabled is False
    assert reg.get("SOLUSDT").enabled is False


def test_additional_symbols_disabled_by_default() -> None:
    reg = build_symbol_registry(default_symbol="ETHUSDT", symbols=["BTCUSDT"])
    btc = reg.get("BTCUSDT")
    assert btc is not None and btc.enabled is False
    # And even its (research-only) allowed modes never include live_mainnet.
    assert TradingMode.live_mainnet not in btc.allowed_trading_modes
    assert TradingMode.bybit_demo not in btc.allowed_trading_modes


def test_default_symbol_allows_demo_but_never_mainnet() -> None:
    reg = build_symbol_registry()
    eth = reg.get("ETHUSDT")
    assert eth.allows_mode(TradingMode.bybit_demo) is True
    assert eth.allows_mode(TradingMode.live_mainnet) is False


def test_registry_from_settings_uses_default_symbol() -> None:
    reg = build_symbol_registry_from_settings(make_settings())
    assert reg.enabled_symbols() == ["ETHUSDT"]


def test_symbol_metadata_and_strategy_allowlist() -> None:
    cfg = SymbolConfig(symbol="ETHUSDT", enabled=True, allowed_strategies=frozenset({"a"}))
    meta = cfg.metadata()
    assert meta["symbol"] == "ETHUSDT" and meta["enabled"] is True
    assert "max_symbol_risk_pct" in meta and "correlation_group" in meta
    assert cfg.allows_strategy("a") is True
    assert cfg.allows_strategy("b") is False
    # Empty allowlist => any strategy allowed.
    assert SymbolConfig(symbol="X").allows_strategy("anything") is True
