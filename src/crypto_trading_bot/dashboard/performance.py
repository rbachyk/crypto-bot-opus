"""Performance analytics computed from persisted ``ClosedTrade`` records.

Reuses the deterministic equity/drawdown helpers from :mod:`analytics.metrics`.
Formula definitions follow CLAUDE.md (profit factor, expectancy, expectancy in R,
R multiple, net profit, equity curve, drawdown). All values are Decimal-exact and
serialized via :func:`decimal_str`.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.metrics import EquityPoint, compute_drawdown_curve
from crypto_trading_bot.db.models import ClosedTrade
from crypto_trading_bot.serialization import decimal_str

_ZERO = Decimal("0")


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, _ZERO) / Decimal(len(values)) if values else _ZERO


def build_equity_curve(
    trades: Sequence[ClosedTrade], starting_equity: Decimal
) -> list[EquityPoint]:
    """Realized equity after each closed trade (ordered by close time)."""
    ordered = sorted(trades, key=lambda t: t.closed_at or t.created_at)
    points = [EquityPoint(index=0, timestamp=None, equity=starting_equity)]
    equity = starting_equity
    for i, trade in enumerate(ordered, start=1):
        equity += trade.net_pnl
        points.append(EquityPoint(index=i, timestamp=trade.closed_at, equity=equity))
    return points


def summarize(trades: Sequence[ClosedTrade], *, starting_equity: Decimal) -> dict[str, Any]:
    """Full performance summary for a set of closed trades."""
    count = len(trades)
    net_pnls = [t.net_pnl for t in trades]
    winners = [t for t in trades if t.net_pnl > 0]
    losers = [t for t in trades if t.net_pnl < 0]

    gross_profit = sum((t.net_pnl for t in winners), _ZERO)
    gross_loss = sum((t.net_pnl for t in losers), _ZERO)  # <= 0
    net_profit = sum(net_pnls, _ZERO)

    win_rate = Decimal(len(winners)) / Decimal(count) if count else _ZERO
    loss_rate = Decimal(len(losers)) / Decimal(count) if count else _ZERO
    average_win = _mean([t.net_pnl for t in winners])
    average_loss = _mean([t.net_pnl for t in losers])
    expectancy = (win_rate * average_win) - (loss_rate * abs(average_loss))
    average_r = _mean([t.r_multiple for t in trades if t.r_multiple is not None])
    profit_factor = (gross_profit / abs(gross_loss)) if gross_loss < 0 else None

    equity_curve = build_equity_curve(trades, starting_equity)
    _, max_dd, max_dd_pct = compute_drawdown_curve(equity_curve)

    return {
        "trade_count": count,
        "wins": len(winners),
        "losses": len(losers),
        "win_rate": decimal_str(win_rate),
        "loss_rate": decimal_str(loss_rate),
        "net_profit": decimal_str(net_profit),
        "gross_profit": decimal_str(gross_profit),
        "gross_loss": decimal_str(gross_loss),
        "total_fees": decimal_str(sum((t.fees for t in trades), _ZERO)),
        "total_funding": decimal_str(sum((t.funding for t in trades), _ZERO)),
        "average_win": decimal_str(average_win),
        "average_loss": decimal_str(average_loss),
        "largest_win": decimal_str(max(net_pnls, default=_ZERO)),
        "largest_loss": decimal_str(min(net_pnls, default=_ZERO)),
        "average_r": decimal_str(average_r),
        "expectancy": decimal_str(expectancy),
        "expectancy_r": decimal_str(average_r),
        "profit_factor": decimal_str(profit_factor),
        "average_planned_rr": decimal_str(
            _mean([t.planned_rr for t in trades if t.planned_rr is not None])
        ),
        "average_realized_rr": decimal_str(
            _mean([t.realized_rr for t in trades if t.realized_rr is not None])
        ),
        "max_drawdown": decimal_str(max_dd),
        "max_drawdown_pct": decimal_str(max_dd_pct),
        "starting_equity": decimal_str(starting_equity),
        "ending_equity": decimal_str(starting_equity + net_profit),
    }


def equity_curve_payload(
    trades: Sequence[ClosedTrade], *, starting_equity: Decimal
) -> dict[str, Any]:
    points = build_equity_curve(trades, starting_equity)
    return {
        "starting_equity": decimal_str(starting_equity),
        "points": [
            {
                "index": p.index,
                "timestamp": p.timestamp.isoformat() if p.timestamp else None,
                "equity": decimal_str(p.equity),
            }
            for p in points
        ],
    }


def _period_key(when: Any, grain: str) -> str:
    """Bucket label for a timestamp at the requested granularity."""
    if grain == "year":
        return when.strftime("%Y")
    if grain == "month":
        return when.strftime("%Y-%m")
    if grain == "week":
        iso = when.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    return when.strftime("%Y-%m-%d")  # day (default)


def timeseries_payload(
    trades: Sequence[ClosedTrade], *, starting_equity: Decimal, grain: str = "day"
) -> dict[str, Any]:
    """Realized P&L bucketed by day/week/month/year + cumulative equity per bucket.

    Feeds the interactive P&L-by-period bar, the equity line, and the calendar heatmap. Buckets
    are ordered chronologically; ``cum_equity`` is the running equity at the **end** of each
    bucket (``starting_equity`` + cumulative net P&L).
    """
    buckets: dict[str, dict[str, Any]] = {}
    for t in trades:
        when = t.closed_at or t.created_at
        if when is None:
            continue
        key = _period_key(when, grain)
        b = buckets.setdefault(key, {"period": key, "net": _ZERO, "trades": 0, "wins": 0})
        b["net"] += t.net_pnl
        b["trades"] += 1
        if t.net_pnl > _ZERO:
            b["wins"] += 1

    out: list[dict[str, Any]] = []
    cum = starting_equity
    for key in sorted(buckets):
        b = buckets[key]
        cum += b["net"]
        n = b["trades"]
        out.append(
            {
                "period": key,
                "net_pnl": decimal_str(b["net"]),
                "trades": n,
                "win_rate": decimal_str(Decimal(b["wins"]) / Decimal(n)) if n else None,
                "cum_equity": decimal_str(cum),
            }
        )
    return {"grain": grain, "starting_equity": decimal_str(starting_equity), "buckets": out}


def drawdown_curve_payload(
    trades: Sequence[ClosedTrade], *, starting_equity: Decimal
) -> dict[str, Any]:
    points = build_equity_curve(trades, starting_equity)
    curve, max_dd, max_dd_pct = compute_drawdown_curve(points)
    return {
        "max_drawdown": decimal_str(max_dd),
        "max_drawdown_pct": decimal_str(max_dd_pct),
        "points": [
            {
                "index": p.index,
                "timestamp": p.timestamp.isoformat() if p.timestamp else None,
                "drawdown": decimal_str(p.drawdown),
                "drawdown_pct": decimal_str(p.drawdown_pct),
            }
            for p in curve
        ],
    }
