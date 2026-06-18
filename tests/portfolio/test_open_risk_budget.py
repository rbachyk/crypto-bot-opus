"""Breakeven-aware open-risk budget: BE+ positions free the risk budget and position slots."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.portfolio.risk_manager import (
    OpenPositionRisk,
    PortfolioRiskConfig,
    PortfolioRiskManager,
    PortfolioState,
    remaining_risk_at_stop,
)
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, TradeProposal

D = Decimal
LONG = PositionSide.long
SHORT = PositionSide.short


# --- the BE-aware risk helper ------------------------------------------------


def test_remaining_risk_long() -> None:
    # Stop below entry → still at risk; stop at/above entry → zero (BE+).
    assert remaining_risk_at_stop(LONG, entry=D("100"), stop=D("99"), quantity=D("2")) == D("2")
    assert remaining_risk_at_stop(LONG, entry=D("100"), stop=D("100"), quantity=D("2")) == D("0")
    assert remaining_risk_at_stop(LONG, entry=D("100"), stop=D("101"), quantity=D("2")) == D("0")


def test_remaining_risk_short() -> None:
    # Stop above entry → still at risk; stop at/below entry → zero (BE+).
    assert remaining_risk_at_stop(SHORT, entry=D("100"), stop=D("101"), quantity=D("2")) == D("2")
    assert remaining_risk_at_stop(SHORT, entry=D("100"), stop=D("100"), quantity=D("2")) == D("0")
    assert remaining_risk_at_stop(SHORT, entry=D("100"), stop=D("99"), quantity=D("2")) == D("0")


def test_remaining_risk_zero_quantity() -> None:
    assert remaining_risk_at_stop(LONG, entry=D("100"), stop=D("90"), quantity=D("0")) == D("0")


def test_open_position_from_stop_and_is_at_risk() -> None:
    at_risk = OpenPositionRisk.from_stop(
        "ETHUSDT", LONG, entry=D("100"), stop=D("99"), quantity=D("1")
    )
    be = OpenPositionRisk.from_stop("ETHUSDT", LONG, entry=D("100"), stop=D("100"), quantity=D("1"))
    assert at_risk.is_at_risk is True and at_risk.risk_amount == D("1")
    assert be.is_at_risk is False and be.risk_amount == D("0")


def test_at_risk_count_excludes_breakeven() -> None:
    state = PortfolioState(
        open_positions=(
            OpenPositionRisk("ETHUSDT", LONG, D("0.5")),  # at risk
            OpenPositionRisk("BTCUSDT", LONG, D("0")),  # BE+ (risk-free)
        )
    )
    assert len(state.open_positions) == 2
    assert state.at_risk_count() == 1
    assert state.total_risk() == D("0.5")  # BE+ contributes nothing


# --- portfolio behavior ------------------------------------------------------


def _two_symbol_manager(
    *, max_total_positions: int = 1, max_total_open: int = 5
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
        engine=RiskEngine(RiskConfig(max_open_positions=max_total_open)),
        config=PortfolioRiskConfig(
            max_total_positions=max_total_positions, max_total_open_positions=max_total_open
        ),
    )


def _btc_long() -> TradeProposal:
    return TradeProposal("BTCUSDT", LONG, D("100"), D("99"))


def _acct() -> AccountState:
    return AccountState.fresh(D("100"))


def test_breakeven_position_frees_a_slot_for_a_new_entry() -> None:
    # At-risk cap = 1. One ETH position already open BUT at breakeven (risk-free) → a new BTC
    # entry is allowed because the BE+ position does not consume the at-risk slot.
    mgr = _two_symbol_manager(max_total_positions=1)
    be_eth = OpenPositionRisk.from_stop(
        "ETHUSDT", LONG, entry=D("100"), stop=D("100"), quantity=D("1")
    )
    state = PortfolioState(open_positions=(be_eth,))
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is True


def test_at_risk_position_still_blocks_the_slot() -> None:
    # Same setup but the ETH position is still at risk → the at-risk cap blocks the new entry.
    mgr = _two_symbol_manager(max_total_positions=1)
    at_risk_eth = OpenPositionRisk("ETHUSDT", LONG, D("0.5"))
    state = PortfolioState(open_positions=(at_risk_eth,))
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "too_many_positions"


def test_breakeven_position_frees_the_risk_budget() -> None:
    # Tight total risk budget. An at-risk ETH near the cap would block BTC; once ETH is BE+
    # (risk 0) the budget has room and BTC is approved.
    mgr = _two_symbol_manager(max_total_positions=3)  # count not binding
    near_cap = PortfolioState(open_positions=(OpenPositionRisk("ETHUSDT", LONG, D("1.4")),))
    blocked = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=near_cap
    )
    assert blocked.approved is False and blocked.decision.reason.value == "portfolio_risk_exceeded"

    freed = PortfolioState(open_positions=(OpenPositionRisk("ETHUSDT", LONG, D("0")),))  # BE+
    allowed = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=freed
    )
    assert allowed.approved is True


def test_total_open_ceiling_blocks_even_risk_free_stacking() -> None:
    # Operational ceiling: even risk-free positions cannot stack without bound.
    mgr = _two_symbol_manager(max_total_positions=1, max_total_open=2)
    state = PortfolioState(
        open_positions=(
            OpenPositionRisk("ETHUSDT", LONG, D("0")),  # BE+
            OpenPositionRisk("SOLUSDT", LONG, D("0")),  # BE+  → 2 total, at ceiling
        )
    )
    d = mgr.evaluate(
        _btc_long(), account=_acct(), trading_mode=TradingMode.backtest, portfolio=state
    )
    assert d.approved is False and d.decision.reason.value == "too_many_positions"


def test_config_rejects_ceiling_below_at_risk_cap() -> None:
    with pytest.raises(ValueError, match="max_total_open_positions"):
        PortfolioRiskConfig(max_total_positions=5, max_total_open_positions=2)
