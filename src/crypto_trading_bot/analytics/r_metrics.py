"""R-multiple trade metrics, grouped by symbol / strategy / side / time (day, week, month).

The research analogue of :mod:`analytics.metrics` (which is currency-based over ``BacktestTrade``):
this operates on **R-multiple** trade records - each a realised R outcome with its MFE/MAE in R, as
produced by the candidate outcome simulation. For any group it reports the metrics discussed across
the project: win rate, average win R, average loss R, expectancy in R, profit factor (in R), and the
MFE/MAE excursions (including winners' adverse heat and losers' favourable give-back).

Pure functions, no I/O. The caller supplies the records (one per trade) and chooses the population
(e.g. executed trades = the real book; passing candidates = the broader entry-edge view).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class TradeRecord:
    """One trade's R-multiple outcome plus the dimensions it can be grouped by."""

    symbol: str
    strategy: str
    side: str  # "long" | "short"
    timestamp: datetime
    realized_r: float
    mfe_r: float  # max favourable excursion, in R
    mae_r: float  # max adverse excursion, in R (<= 0)


@dataclass(frozen=True)
class RMetrics:
    """Aggregate R-multiple metrics for one group of trades."""

    n: int
    wins: int
    losses: int
    scratches: int
    win_rate: float
    expectancy_r: float  # mean realised R per trade (= expectancy in R)
    avg_win_r: float
    avg_loss_r: float  # <= 0
    profit_factor: float | None  # gross win R / |gross loss R|; None when there is no loss
    avg_mfe_r: float
    avg_mae_r: float
    winner_mae_r: float  # avg adverse R taken by WINNING trades (heat winners endured)
    loser_mfe_r: float  # avg favourable R reached by LOSING trades (give-back => mgmt, not entry)
    largest_win_r: float
    largest_loss_r: float
    total_r: float

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "wins": self.wins,
            "losses": self.losses,
            "scratches": self.scratches,
            "win_rate": self.win_rate,
            "expectancy_r": self.expectancy_r,
            "avg_win_r": self.avg_win_r,
            "avg_loss_r": self.avg_loss_r,
            "profit_factor": self.profit_factor,
            "avg_mfe_r": self.avg_mfe_r,
            "avg_mae_r": self.avg_mae_r,
            "winner_mae_r": self.winner_mae_r,
            "loser_mfe_r": self.loser_mfe_r,
            "largest_win_r": self.largest_win_r,
            "largest_loss_r": self.largest_loss_r,
            "total_r": self.total_r,
        }


def compute(records: Sequence[TradeRecord]) -> RMetrics:
    """Aggregate R-multiple metrics over ``records`` (winners = realised R > 0, losers = R < 0)."""
    n = len(records)
    if n == 0:
        return RMetrics(
            n=0, wins=0, losses=0, scratches=0, win_rate=0.0, expectancy_r=0.0,
            avg_win_r=0.0, avg_loss_r=0.0, profit_factor=None, avg_mfe_r=0.0, avg_mae_r=0.0,
            winner_mae_r=0.0, loser_mfe_r=0.0, largest_win_r=0.0, largest_loss_r=0.0, total_r=0.0,
        )
    rs = [r.realized_r for r in records]
    winners = [r for r in records if r.realized_r > 0]
    losers = [r for r in records if r.realized_r < 0]
    gross_win = sum(r.realized_r for r in winners)
    gross_loss = sum(r.realized_r for r in losers)  # <= 0
    return RMetrics(
        n=n,
        wins=len(winners),
        losses=len(losers),
        scratches=n - len(winners) - len(losers),
        win_rate=_round(len(winners) / n),
        expectancy_r=_round(sum(rs) / n),
        avg_win_r=_avg([r.realized_r for r in winners]),
        avg_loss_r=_avg([r.realized_r for r in losers]),
        profit_factor=(_round(gross_win / abs(gross_loss)) if gross_loss < 0 else None),
        avg_mfe_r=_avg([r.mfe_r for r in records]),
        avg_mae_r=_avg([r.mae_r for r in records]),
        winner_mae_r=_avg([r.mae_r for r in winners]),
        loser_mfe_r=_avg([r.mfe_r for r in losers]),
        largest_win_r=_round(max(rs)),
        largest_loss_r=_round(min(rs)),
        total_r=_round(sum(rs)),
    )


def group_by(
    records: Sequence[TradeRecord], key: Callable[[TradeRecord], str]
) -> dict[str, dict[str, object]]:
    """Group records by ``key`` and compute metrics per group (ordered by trade count, desc)."""
    groups: dict[str, list[TradeRecord]] = {}
    for r in records:
        groups.setdefault(key(r), []).append(r)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return {name: compute(rows).to_dict() for name, rows in ordered}


def day_key(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%d")


def week_key(ts: datetime) -> str:
    """ISO year-week, e.g. ``2024-W03`` (weeks span the ISO year, not the calendar year)."""
    iso = ts.isocalendar()
    return f"{iso.year:04d}-W{iso.week:02d}"


def month_key(ts: datetime) -> str:
    return ts.strftime("%Y-%m")


def metrics_report(records: Sequence[TradeRecord]) -> dict[str, object]:
    """Overall metrics + the same grouped by symbol / strategy / side / day / week / month."""
    return {
        "n": len(records),
        "overall": compute(records).to_dict(),
        "by_symbol": group_by(records, lambda r: r.symbol),
        "by_strategy": group_by(records, lambda r: r.strategy),
        "by_side": group_by(records, lambda r: r.side),
        "by_day": group_by(records, lambda r: day_key(r.timestamp)),
        "by_week": group_by(records, lambda r: week_key(r.timestamp)),
        "by_month": group_by(records, lambda r: month_key(r.timestamp)),
    }


def _avg(values: Sequence[float]) -> float:
    return _round(sum(values) / len(values)) if values else 0.0


def _round(value: float) -> float:
    return round(value, 4)
