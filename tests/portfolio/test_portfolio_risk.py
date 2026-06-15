"""Centralized portfolio risk manager — caps, gates, final authority (Phase 17)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.portfolio.risk_manager import (
    OpenPositionRisk,
    PortfolioRiskConfig,
    PortfolioRiskManager,
    PortfolioState,
)
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal

D = Decimal


def _eth_long() -> TradeProposal:
    return TradeProposal("ETHUSDT", PositionSide.long, D("100"), D("99"))  # 1% stop


def _btc_long() -> TradeProposal:
    return TradeProposal("BTCUSDT", PositionSide.long, D("100"), D("99"))


def _two_symbol_manager(
    *, max_total_positions: int = 2, max_total_risk_pct: str = "1.5", max_corr: str = "1.0"
) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    reg.upsert(
        replace(
            reg.get("BTCUSDT"),
            enabled=True,
            allowed_trading_modes=frozenset({TradingMode.backtest}),
        )
    )
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=max_total_positions)),
        config=PortfolioRiskConfig(
            max_total_positions=max_total_positions,
            max_total_risk_pct=D(max_total_risk_pct),
            max_correlated_risk_pct=D(max_corr),
        ),
    )


def _acct() -> AccountState:
    return AccountState.fresh(D("100"))


# --- approval + sizing authority --------------------------------------------


def test_enabled_symbol_approved_and_sized_by_risk_engine() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    d = mgr.evaluate(_eth_long(), account=_acct(), trading_mode=TradingMode.backtest)
    assert d.approved is True
    assert d.decision.approved_quantity is not None and d.decision.risk_amount is not None
    assert d.symbol == "ETHUSDT" and d.bot_instance_id == "opus"


# --- symbol gates -----------------------------------------------------------


def test_disabled_symbol_cannot_generate_executable_proposal() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry(symbols=["BTCUSDT"]))
    d = mgr.evaluate(_btc_long(), account=_acct(), trading_mode=TradingMode.backtest)
    assert d.approved is False and d.decision.reason.value == "symbol_disabled"


def test_symbol_mode_not_allowed() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    d = mgr.evaluate(_eth_long(), account=_acct(), trading_mode=TradingMode.live_mainnet)
    assert d.approved is False and d.decision.reason.value == "symbol_mode_not_allowed"


def test_symbol_pause_blocks_only_that_symbol() -> None:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    reg.upsert(replace(reg.get("ETHUSDT"), paused=True))
    reg.upsert(
        replace(
            reg.get("BTCUSDT"),
            enabled=True,
            allowed_trading_modes=frozenset({TradingMode.backtest}),
        )
    )
    mgr = PortfolioRiskManager(reg)
    eth = mgr.evaluate(_eth_long(), account=_acct(), trading_mode=TradingMode.backtest)
    btc = mgr.evaluate(_btc_long(), account=_acct(), trading_mode=TradingMode.backtest)
    assert eth.approved is False and eth.decision.reason.value == "symbol_paused"
    assert btc.approved is True  # other symbol unaffected


def test_symbol_kill_switch_blocks_that_symbol() -> None:
    reg = build_symbol_registry()
    reg.upsert(replace(reg.get("ETHUSDT"), kill_switch=True))
    d = PortfolioRiskManager(reg).evaluate(
        _eth_long(), account=_acct(), trading_mode=TradingMode.backtest
    )
    assert d.approved is False and d.decision.reason.value == "symbol_kill_switch"


# --- global gates -----------------------------------------------------------


def test_global_emergency_stop_blocks_all_symbols() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    state = PortfolioState(emergency_stop_active=True)
    d = mgr.evaluate(
        _eth_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "emergency_stop_active"


def test_global_pause_blocks_all_symbols() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    state = PortfolioState(global_paused=True)
    d = mgr.evaluate(
        _eth_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "global_pause"


def test_market_emergency_stop_also_blocks() -> None:
    mgr = PortfolioRiskManager(build_symbol_registry())
    d = mgr.evaluate(
        _eth_long(),
        account=_acct(),
        trading_mode=TradingMode.backtest,
        market=MarketConditions(emergency_stop_active=True),
    )
    assert d.approved is False and d.decision.reason.value == "emergency_stop_active"


# --- position counts --------------------------------------------------------


def test_max_total_positions_enforced() -> None:
    mgr = _two_symbol_manager(max_total_positions=1)
    state = PortfolioState(
        open_positions=(OpenPositionRisk("ETHUSDT", PositionSide.long, D("0.5")),)
    )
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "too_many_positions"


def test_max_positions_per_symbol_enforced() -> None:
    mgr = _two_symbol_manager(max_total_positions=3)
    state = PortfolioState(
        open_positions=(OpenPositionRisk("ETHUSDT", PositionSide.long, D("0.3")),)
    )
    d = mgr.evaluate(
        _eth_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    # default per-symbol cap is 1 -> a second ETH position is blocked
    assert d.approved is False and d.decision.reason.value == "max_symbol_positions"


# --- risk caps --------------------------------------------------------------


def test_total_portfolio_risk_at_stop_capped() -> None:
    mgr = _two_symbol_manager(max_total_risk_pct="1.5")
    # existing 1.2 + new 0.5 = 1.7 > 1.5 cap
    state = PortfolioState(
        open_positions=(OpenPositionRisk("ETHUSDT", PositionSide.long, D("1.2")),)
    )
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "portfolio_risk_exceeded"


def test_per_symbol_risk_at_stop_capped() -> None:
    # Same symbol can only hold 1 position (count cap), so test the symbol-risk cap with a
    # per-symbol max of 2 positions but a tight symbol risk cap.
    reg = build_symbol_registry()
    reg.upsert(replace(reg.get("ETHUSDT"), max_symbol_risk_pct=D("0.4"), max_open_positions=2))
    mgr = PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=2)),
        config=PortfolioRiskConfig(max_total_positions=2),
    )
    state = PortfolioState(
        open_positions=(OpenPositionRisk("ETHUSDT", PositionSide.long, D("0.2")),)
    )
    d = mgr.evaluate(
        _eth_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    # 0.2 existing + 0.5 new = 0.7 > 0.4% of 100 = 0.4 -> symbol risk cap
    assert d.approved is False and d.decision.reason.value == "symbol_risk_exceeded"


def test_correlated_directional_exposure_capped() -> None:
    mgr = _two_symbol_manager(max_total_risk_pct="5.0", max_corr="1.0")
    # crypto_major + long: existing 0.8 + new 0.5 = 1.3 > 1.0 cap (total 1.3 < 5 ok)
    state = PortfolioState(
        open_positions=(OpenPositionRisk("ETHUSDT", PositionSide.long, D("0.8")),)
    )
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "correlated_exposure_exceeded"


def test_portfolio_never_approves_an_engine_rejected_trade() -> None:
    # An invalid stop (above entry for a long) -> the deterministic engine rejects;
    # the portfolio manager must surface that, never override it.
    mgr = PortfolioRiskManager(build_symbol_registry())
    bad = TradeProposal("ETHUSDT", PositionSide.long, D("100"), D("105"))  # stop above entry
    d = mgr.evaluate(bad, account=_acct(), trading_mode=TradingMode.backtest)
    assert d.approved is False and d.decision.reason.value == "invalid_stop_loss"
