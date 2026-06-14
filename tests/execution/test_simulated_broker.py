"""SimulatedBroker: conservative fills, exits, intrabar ambiguity (no DB)."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.backtest.costs import ZERO_COST_MODEL
from crypto_trading_bot.backtest.models import ExitReason
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import OrderIntent
from tests.execution.helpers import candle

D = Decimal


def _intent(side: PositionSide = PositionSide.long) -> OrderIntent:
    return OrderIntent(
        client_order_id="CBOT_OPUS-x",
        symbol="ETHUSDT",
        side=side,
        order_type="market",
        quantity=D("0.1"),
        reference_price=D("100"),
        stop_loss=D("95") if side == PositionSide.long else D("105"),
        take_profit=D("110") if side == PositionSide.long else D("90"),
        strategy_name="t",
        rationale="t",
    )


def test_zero_cost_take_profit_economics() -> None:
    broker = SimulatedBroker(ZERO_COST_MODEL)
    pos = broker.open_position(_intent(), bar_index=0, when=candle(0, "1", "1", "1", "1").open_time)
    assert broker.has_position()
    res = broker.resolve_exit(candle(1, "100", "111", "100", "110"), 1)
    assert res is not None and res.reason is ExitReason.take_profit
    econ = broker.close_position(res, bar_index=1)
    assert econ.net_pnl == (D("110") - D("100")) * D("0.1")  # zero cost
    assert econ.r_multiple == D("2")  # reward 10 / risk 5
    assert not broker.has_position()
    assert pos.side is PositionSide.long


def test_intrabar_conflict_resolves_to_stop() -> None:
    broker = SimulatedBroker(ZERO_COST_MODEL)
    broker.open_position(_intent(), bar_index=0, when=candle(0, "1", "1", "1", "1").open_time)
    res = broker.resolve_exit(candle(1, "100", "111", "94", "100"), 1)  # both touched
    assert res is not None
    assert res.reason is ExitReason.stop_loss
    assert res.ambiguous is True


def test_time_exit() -> None:
    broker = SimulatedBroker(ZERO_COST_MODEL, max_holding_bars=1)
    broker.open_position(_intent(), bar_index=0, when=candle(0, "1", "1", "1", "1").open_time)
    assert broker.resolve_exit(candle(0, "100", "101", "99", "100"), 0) is None  # held 0 bars
    res = broker.resolve_exit(candle(1, "100", "101", "99", "100"), 1)  # held 1 bar
    assert res is not None and res.reason is ExitReason.time_exit


def test_short_take_profit() -> None:
    broker = SimulatedBroker(ZERO_COST_MODEL)
    broker.open_position(
        _intent(PositionSide.short), bar_index=0, when=candle(0, "1", "1", "1", "1").open_time
    )
    res = broker.resolve_exit(candle(1, "100", "100", "88", "92"), 1)  # low<=90 target
    assert res is not None and res.reason is ExitReason.take_profit
    econ = broker.close_position(res, bar_index=1)
    assert econ.net_pnl > 0
