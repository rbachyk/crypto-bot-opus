"""Performance breakdowns by dimension (side, strategy, session)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.analytics.breakdowns import (
    breakdown_to_dict,
    by_session,
    by_side,
    by_strategy,
)
from crypto_trading_bot.backtest.models import BacktestTrade, ExitReason

D = Decimal


def _trade(
    *, side: str = "long", net: str = "1", strategy: str = "s1", hour: int = 9
) -> BacktestTrade:
    n = D(net)
    entry = datetime(2026, 6, 1, hour, 0, tzinfo=UTC)
    exit_ = datetime(2026, 6, 1, hour, 5, tzinfo=UTC)
    return BacktestTrade(
        symbol="ETHUSDT",
        timeframe="1m",
        side=side,
        entry_time=entry,
        exit_time=exit_,
        entry_price=D("2000"),
        exit_price=D("2010"),
        quantity=D("0.1"),
        stop_loss=D("1990"),
        take_profit=D("2040"),
        gross_pnl=n,
        fees=D("0"),
        slippage_cost=D("0"),
        spread_cost=D("0"),
        net_pnl=n,
        initial_risk=D("10"),
        r_multiple=n / D("10"),
        planned_rr=D("2"),
        realized_rr=D("1"),
        bars_held=5,
        exit_reason=ExitReason.take_profit,
        ambiguous=False,
        strategy_name=strategy,
        strategy_version="0.1.0",
    )


def test_by_side() -> None:
    trades = [
        _trade(side="long", net="20"),
        _trade(side="short", net="-5"),
        _trade(side="long", net="10"),
    ]
    bd = by_side(trades, starting_equity=D("100"))
    assert set(bd) == {"long", "short"}
    assert bd["long"].trade_count == 2
    assert bd["long"].net_profit == D("30")
    assert bd["short"].net_profit == D("-5")


def test_by_strategy() -> None:
    trades = [
        _trade(strategy="a", net="5"),
        _trade(strategy="b", net="-2"),
        _trade(strategy="a", net="3"),
    ]
    bd = by_strategy(trades, starting_equity=D("100"))
    assert bd["a"].trade_count == 2
    assert bd["b"].trade_count == 1


def test_by_session_groups_by_hour() -> None:
    trades = [_trade(hour=9), _trade(hour=9), _trade(hour=14)]
    bd = by_session(trades, starting_equity=D("100"))
    assert set(bd) == {"09", "14"}
    assert bd["09"].trade_count == 2


def test_breakdown_to_dict_is_compact() -> None:
    bd = by_side([_trade(side="long", net="7")], starting_equity=D("100"))
    out = breakdown_to_dict(bd)
    assert out["long"]["trade_count"] == 1
    assert out["long"]["net_profit"] == "7"
    assert {"win_rate", "expectancy", "profit_factor", "max_drawdown"} <= set(out["long"])
