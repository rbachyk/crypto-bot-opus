"""Integration: build a risk proposal from a strategy Signal and from settings."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.risk import AccountState, RiskEngine, TradeProposal
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType
from tests.conftest import make_settings

D = Decimal


def test_proposal_from_strategy_signal() -> None:
    signal = Signal(SignalType.long, stop_loss=D("1980"), take_profit=D("2040"), rationale="x")
    proposal = TradeProposal.from_signal(
        signal, symbol="ETHUSDT", entry_price=D("2000"), strategy_name="ma_trend_pullback"
    )
    assert proposal.side is PositionSide.long
    assert proposal.stop_loss == D("1980")

    decision = RiskEngine().evaluate(proposal, AccountState.fresh(D("100")))
    assert decision.approved is True
    assert decision.bot_instance_id == "opus"


def test_flat_signal_cannot_become_proposal() -> None:
    import pytest

    with pytest.raises(ValueError):
        TradeProposal.from_signal(FLAT, symbol="ETHUSDT", entry_price=D("2000"))


def test_engine_from_settings_uses_conservative_defaults_and_opus_id() -> None:
    settings = make_settings()
    engine = RiskEngine.from_settings(settings)
    assert engine.bot_instance_id == "opus"
    # Pulled the conservative ~$100 risk settings.
    assert engine.config.risk_per_trade_pct == D("0.5")
    assert engine.config.max_leverage == D("2")

    decision = engine.evaluate(
        TradeProposal(
            symbol="ETHUSDT",
            side=PositionSide.long,
            entry_price=D("2000"),
            stop_loss=D("1980"),
        ),
        AccountState.fresh(Decimal(str(settings.account_starting_capital_usd))),
    )
    assert decision.approved is True
    # 0.5% of $100 risked over a $20 stop = 0.025 ETH.
    assert decision.approved_quantity == D("0.025000")
    assert decision.risk_amount == D("0.500000")
