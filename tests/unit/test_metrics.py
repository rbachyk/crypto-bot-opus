"""Metric formula correctness (expectancy, profit factor, R, drawdown, equity)."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.analytics.metrics import (
    build_equity_curve,
    compute_drawdown_curve,
    compute_metrics,
)
from crypto_trading_bot.backtest.models import BacktestTrade, ExitReason
from crypto_trading_bot.domain.market_data import utc_from_millis

MIN = 60_000


def trade(
    net_pnl: str,
    *,
    initial_risk: str = "10",
    r_multiple: str | None = None,
    planned_rr: str = "2",
    realized_rr: str = "2",
    fees: str = "0",
    slippage: str = "0",
    spread: str = "0",
    bars: int = 1,
    side: str = "long",
    ambiguous: bool = False,
    entry_ms: int = 0,
    exit_ms: int = MIN,
) -> BacktestTrade:
    net = Decimal(net_pnl)
    risk = Decimal(initial_risk)
    rm = Decimal(r_multiple) if r_multiple is not None else net / risk
    return BacktestTrade(
        symbol="ETHUSDT",
        timeframe="1m",
        side=side,
        entry_time=utc_from_millis(entry_ms),
        exit_time=utc_from_millis(exit_ms),
        entry_price=Decimal("100"),
        exit_price=Decimal("100"),
        quantity=Decimal("1"),
        stop_loss=Decimal("95"),
        take_profit=Decimal("110"),
        gross_pnl=net,
        fees=Decimal(fees),
        slippage_cost=Decimal(slippage),
        spread_cost=Decimal(spread),
        net_pnl=net,
        initial_risk=risk,
        r_multiple=rm,
        planned_rr=Decimal(planned_rr),
        realized_rr=Decimal(realized_rr),
        bars_held=bars,
        exit_reason=ExitReason.take_profit,
        ambiguous=ambiguous,
    )


def _sample() -> list[BacktestTrade]:
    # net: +20, -10, +30, -10  (wins=2, losses=2)
    return [
        trade("20", initial_risk="10"),
        trade("-10", initial_risk="10"),
        trade("30", initial_risk="10"),
        trade("-10", initial_risk="10"),
    ]


def test_profit_factor() -> None:
    m = compute_metrics(_sample(), starting_equity=Decimal("100"))
    assert m.gross_profit == Decimal("50")
    assert m.gross_loss == Decimal("-20")
    assert m.profit_factor == Decimal("2.5")  # 50 / |-20|


def test_profit_factor_undefined_without_losses() -> None:
    m = compute_metrics([trade("20"), trade("10")], starting_equity=Decimal("100"))
    assert m.profit_factor is None


def test_expectancy() -> None:
    m = compute_metrics(_sample(), starting_equity=Decimal("100"))
    # (0.5 * 25) - (0.5 * 10) = 7.5
    assert m.win_rate == Decimal("0.5")
    assert m.average_win == Decimal("25")
    assert m.average_loss == Decimal("-10")
    assert m.expectancy == Decimal("7.5")


def test_expectancy_in_r_is_average_r() -> None:
    m = compute_metrics(_sample(), starting_equity=Decimal("100"))
    # R multiples: 2, -1, 3, -1 -> average 0.75
    assert m.average_r == Decimal("0.75")
    assert m.expectancy_r == m.average_r


def test_r_multiple_default_is_net_over_risk() -> None:
    t = trade("30", initial_risk="12")
    assert t.r_multiple == Decimal("30") / Decimal("12")


def test_net_and_largest() -> None:
    m = compute_metrics(_sample(), starting_equity=Decimal("100"))
    assert m.net_profit == Decimal("30")
    assert m.largest_win == Decimal("30")
    assert m.largest_loss == Decimal("-10")


def test_equity_curve_is_deterministic_and_correct() -> None:
    curve = build_equity_curve(_sample(), Decimal("100"))
    assert [p.equity for p in curve] == [
        Decimal("100"),
        Decimal("120"),
        Decimal("110"),
        Decimal("140"),
        Decimal("130"),
    ]
    # Recomputing yields an identical curve.
    again = build_equity_curve(_sample(), Decimal("100"))
    assert [p.equity for p in again] == [p.equity for p in curve]


def test_drawdown() -> None:
    curve = build_equity_curve(_sample(), Decimal("100"))
    _, max_dd, max_dd_pct = compute_drawdown_curve(curve)
    # Peaks 100,120,120,140,140 → drawdowns 0,0,10,0,10 → max 10.
    assert max_dd == Decimal("10")
    assert max_dd_pct == Decimal("10") / Decimal("120")


def test_consecutive_streaks() -> None:
    trades = [trade("10"), trade("10"), trade("-5"), trade("10"), trade("10"), trade("10")]
    m = compute_metrics(trades, starting_equity=Decimal("100"))
    assert m.max_consecutive_wins == 3
    assert m.max_consecutive_losses == 1


def test_empty_metrics_are_safe() -> None:
    m = compute_metrics([], starting_equity=Decimal("100"))
    assert m.trade_count == 0
    assert m.net_profit == Decimal("0")
    assert m.profit_factor is None
    assert m.max_drawdown == Decimal("0")
    assert m.ending_equity == Decimal("100")
    assert [p.equity for p in m.equity_curve] == [Decimal("100")]


def test_cost_aggregates_sum() -> None:
    trades = [
        trade("10", fees="0.5", slippage="0.2", spread="0.1"),
        trade("-5", fees="0.5", slippage="0.2", spread="0.1"),
    ]
    m = compute_metrics(trades, starting_equity=Decimal("100"))
    assert m.total_fees == Decimal("1.0")
    assert m.total_slippage == Decimal("0.4")
    assert m.total_spread == Decimal("0.2")
