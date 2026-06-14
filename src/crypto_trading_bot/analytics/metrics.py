"""Deterministic performance metrics, equity curve, and drawdown.

Formula reference (CLAUDE.md):

* net profit        = sum of per-trade net P&L (after fees + estimated costs)
* gross profit      = sum of net P&L of winning trades
* gross loss        = sum of net P&L of losing trades (<= 0)
* profit factor     = gross_profit / |gross_loss|
* win rate          = winners / trade_count
* expectancy        = (win_rate * avg_win) - (loss_rate * |avg_loss|)
* R multiple        = net_pnl / initial_risk_at_stop
* expectancy in R   = average R multiple per trade
* max drawdown      = largest peak-to-trough drop of the (realized) equity curve
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from crypto_trading_bot.serialization import decimal_str

if TYPE_CHECKING:
    # Type-only import: avoids an analytics<->backtest circular import at runtime.
    # ``compute_metrics`` operates on any trade-like object (duck-typed).
    from crypto_trading_bot.backtest.models import BacktestTrade

_ZERO = Decimal("0")


def _mean(values: Sequence[Decimal]) -> Decimal:
    if not values:
        return _ZERO
    return sum(values, _ZERO) / Decimal(len(values))


@dataclass(frozen=True)
class EquityPoint:
    index: int
    timestamp: datetime | None
    equity: Decimal


@dataclass(frozen=True)
class DrawdownPoint:
    index: int
    timestamp: datetime | None
    drawdown: Decimal
    drawdown_pct: Decimal


def build_equity_curve(
    trades: Sequence[BacktestTrade], starting_equity: Decimal
) -> list[EquityPoint]:
    """Realized equity after each closed trade, seeded with the starting equity."""
    points = [EquityPoint(index=0, timestamp=None, equity=starting_equity)]
    equity = starting_equity
    for i, trade in enumerate(trades, start=1):
        equity += trade.net_pnl
        points.append(EquityPoint(index=i, timestamp=trade.exit_time, equity=equity))
    return points


def compute_drawdown_curve(
    equity_curve: Sequence[EquityPoint],
) -> tuple[list[DrawdownPoint], Decimal, Decimal]:
    """Return (drawdown curve, max drawdown, max drawdown pct)."""
    if not equity_curve:
        return [], _ZERO, _ZERO

    peak = equity_curve[0].equity
    max_dd = _ZERO
    max_dd_pct = _ZERO
    points: list[DrawdownPoint] = []
    for p in equity_curve:
        if p.equity > peak:
            peak = p.equity
        drawdown = peak - p.equity
        drawdown_pct = (drawdown / peak) if peak > 0 else _ZERO
        points.append(DrawdownPoint(p.index, p.timestamp, drawdown, drawdown_pct))
        if drawdown > max_dd:
            max_dd = drawdown
        if drawdown_pct > max_dd_pct:
            max_dd_pct = drawdown_pct
    return points, max_dd, max_dd_pct


def _max_streak(trades: Sequence[BacktestTrade], *, wins: bool) -> int:
    best = current = 0
    for t in trades:
        matches = t.is_win if wins else t.net_pnl < 0
        if matches:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


@dataclass(frozen=True)
class PerformanceMetrics:
    trade_count: int
    wins: int
    losses: int
    scratches: int
    win_rate: Decimal
    loss_rate: Decimal
    net_profit: Decimal
    gross_profit: Decimal
    gross_loss: Decimal
    total_fees: Decimal
    total_slippage: Decimal
    total_spread: Decimal
    total_funding: Decimal
    average_win: Decimal
    average_loss: Decimal
    largest_win: Decimal
    largest_loss: Decimal
    average_r: Decimal
    expectancy: Decimal
    expectancy_r: Decimal
    profit_factor: Decimal | None
    average_planned_rr: Decimal
    average_realized_rr: Decimal
    max_drawdown: Decimal
    max_drawdown_pct: Decimal
    max_consecutive_wins: int
    max_consecutive_losses: int
    average_holding_seconds: float
    average_holding_bars: Decimal
    starting_equity: Decimal
    ending_equity: Decimal
    ambiguous_count: int
    equity_curve: list[EquityPoint] = field(default_factory=list)
    drawdown_curve: list[DrawdownPoint] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_count": self.trade_count,
            "wins": self.wins,
            "losses": self.losses,
            "scratches": self.scratches,
            "win_rate": decimal_str(self.win_rate),
            "loss_rate": decimal_str(self.loss_rate),
            "net_profit": decimal_str(self.net_profit),
            "gross_profit": decimal_str(self.gross_profit),
            "gross_loss": decimal_str(self.gross_loss),
            "total_fees": decimal_str(self.total_fees),
            "total_slippage": decimal_str(self.total_slippage),
            "total_spread": decimal_str(self.total_spread),
            "total_funding": decimal_str(self.total_funding),
            "average_win": decimal_str(self.average_win),
            "average_loss": decimal_str(self.average_loss),
            "largest_win": decimal_str(self.largest_win),
            "largest_loss": decimal_str(self.largest_loss),
            "average_r": decimal_str(self.average_r),
            "expectancy": decimal_str(self.expectancy),
            "expectancy_r": decimal_str(self.expectancy_r),
            "profit_factor": decimal_str(self.profit_factor),
            "average_planned_rr": decimal_str(self.average_planned_rr),
            "average_realized_rr": decimal_str(self.average_realized_rr),
            "max_drawdown": decimal_str(self.max_drawdown),
            "max_drawdown_pct": decimal_str(self.max_drawdown_pct),
            "max_consecutive_wins": self.max_consecutive_wins,
            "max_consecutive_losses": self.max_consecutive_losses,
            "average_holding_seconds": self.average_holding_seconds,
            "average_holding_bars": decimal_str(self.average_holding_bars),
            "starting_equity": decimal_str(self.starting_equity),
            "ending_equity": decimal_str(self.ending_equity),
            "ambiguous_count": self.ambiguous_count,
            "equity_curve": [decimal_str(p.equity) for p in self.equity_curve],
            "drawdown_curve": [decimal_str(p.drawdown) for p in self.drawdown_curve],
        }


def compute_metrics(
    trades: Sequence[BacktestTrade], *, starting_equity: Decimal
) -> PerformanceMetrics:
    """Compute all performance metrics for a list of closed trades."""
    count = len(trades)
    net_pnls = [t.net_pnl for t in trades]
    winners = [t for t in trades if t.net_pnl > 0]
    losers = [t for t in trades if t.net_pnl < 0]
    scratches = count - len(winners) - len(losers)

    gross_profit = sum((t.net_pnl for t in winners), _ZERO)
    gross_loss = sum((t.net_pnl for t in losers), _ZERO)  # <= 0
    net_profit = sum(net_pnls, _ZERO)

    win_rate = Decimal(len(winners)) / Decimal(count) if count else _ZERO
    loss_rate = Decimal(len(losers)) / Decimal(count) if count else _ZERO
    average_win = _mean([t.net_pnl for t in winners])
    average_loss = _mean([t.net_pnl for t in losers])  # <= 0
    largest_win = max(net_pnls, default=_ZERO)
    largest_loss = min(net_pnls, default=_ZERO)

    expectancy = (win_rate * average_win) - (loss_rate * abs(average_loss))
    # R is net_pnl / initial_risk; skip trades where it is unavailable (None).
    average_r = _mean([t.r_multiple for t in trades if t.r_multiple is not None])
    profit_factor = (gross_profit / abs(gross_loss)) if gross_loss < 0 else None

    equity_curve = build_equity_curve(trades, starting_equity)
    drawdown_curve, max_dd, max_dd_pct = compute_drawdown_curve(equity_curve)

    return PerformanceMetrics(
        trade_count=count,
        wins=len(winners),
        losses=len(losers),
        scratches=scratches,
        win_rate=win_rate,
        loss_rate=loss_rate,
        net_profit=net_profit,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        total_fees=sum((t.fees for t in trades), _ZERO),
        total_slippage=sum((t.slippage_cost for t in trades), _ZERO),
        total_spread=sum((t.spread_cost for t in trades), _ZERO),
        total_funding=sum((t.funding for t in trades), _ZERO),
        average_win=average_win,
        average_loss=average_loss,
        largest_win=largest_win,
        largest_loss=largest_loss,
        average_r=average_r,
        expectancy=expectancy,
        expectancy_r=average_r,
        profit_factor=profit_factor,
        average_planned_rr=_mean([t.planned_rr for t in trades]),
        average_realized_rr=_mean([t.realized_rr for t in trades]),
        max_drawdown=max_dd,
        max_drawdown_pct=max_dd_pct,
        max_consecutive_wins=_max_streak(trades, wins=True),
        max_consecutive_losses=_max_streak(trades, wins=False),
        average_holding_seconds=(
            float(_mean([Decimal(str(t.holding_seconds)) for t in trades])) if trades else 0.0
        ),
        average_holding_bars=_mean([Decimal(t.bars_held) for t in trades]),
        starting_equity=starting_equity,
        ending_equity=starting_equity + net_profit,
        ambiguous_count=sum(1 for t in trades if t.ambiguous),
        equity_curve=equity_curve,
        drawdown_curve=drawdown_curve,
    )
