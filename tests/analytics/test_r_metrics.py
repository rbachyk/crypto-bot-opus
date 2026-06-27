"""R-multiple trade metrics: aggregation correctness + grouping by symbol/strategy/side/time."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from crypto_trading_bot.analytics import r_metrics
from crypto_trading_bot.analytics.r_metrics import TradeRecord

pytestmark = pytest.mark.unit


def _rec(
    r: float, *, symbol: str = "BTCUSDT", strategy: str = "rsp", side: str = "long",
    mfe: float | None = None, mae: float | None = None,
    ts: datetime = datetime(2024, 1, 1, tzinfo=UTC),
) -> TradeRecord:
    return TradeRecord(
        symbol=symbol, strategy=strategy, side=side, timestamp=ts,
        realized_r=r, mfe_r=mfe if mfe is not None else max(r, 0.0),
        mae_r=mae if mae is not None else min(r, 0.0),
    )


def test_empty_records_is_zeroed_with_no_profit_factor() -> None:
    m = r_metrics.compute([])
    assert m.n == 0 and m.win_rate == 0.0 and m.expectancy_r == 0.0
    assert m.profit_factor is None


def test_core_metrics_match_hand_computed_values() -> None:
    # 2 winners (+2R, +1R), 2 losers (-1R, -1R), 1 scratch (0R).
    recs = [_rec(2.0), _rec(1.0), _rec(-1.0), _rec(-1.0), _rec(0.0)]
    m = r_metrics.compute(recs)
    assert m.n == 5 and m.wins == 2 and m.losses == 2 and m.scratches == 1
    assert m.win_rate == 0.4  # 2/5
    assert m.expectancy_r == 0.2  # (2+1-1-1+0)/5
    assert m.avg_win_r == 1.5  # (2+1)/2
    assert m.avg_loss_r == -1.0  # (-1-1)/2
    assert m.profit_factor == 1.5  # gross win 3 / |gross loss 2|
    assert m.total_r == 1.0
    assert m.largest_win_r == 2.0 and m.largest_loss_r == -1.0


def test_profit_factor_is_gross_win_over_gross_loss() -> None:
    m = r_metrics.compute([_rec(3.0), _rec(1.0), _rec(-2.0)])
    assert m.profit_factor == 2.0  # (3+1) / abs(-2)


def test_profit_factor_none_when_no_losers() -> None:
    assert r_metrics.compute([_rec(1.0), _rec(2.0)]).profit_factor is None


def test_winner_mae_and_loser_mfe_excursions() -> None:
    # A winner that dipped to -0.5R first; a loser that ran to +0.8R then gave it back.
    winner = _rec(2.0, mfe=2.0, mae=-0.5)
    loser = _rec(-1.0, mfe=0.8, mae=-1.0)
    m = r_metrics.compute([winner, loser])
    assert m.winner_mae_r == -0.5  # heat the winner endured
    assert m.loser_mfe_r == 0.8  # give-back of the loser (a management, not entry, problem)


def test_group_by_symbol_partitions_and_orders_by_count() -> None:
    recs = [
        _rec(1.0, symbol="BTCUSDT"), _rec(-1.0, symbol="BTCUSDT"),
        _rec(2.0, symbol="ETHUSDT"),
    ]
    grouped = r_metrics.group_by(recs, lambda r: r.symbol)
    assert list(grouped.keys()) == ["BTCUSDT", "ETHUSDT"]  # BTC has more -> first
    assert grouped["BTCUSDT"]["n"] == 2 and grouped["ETHUSDT"]["n"] == 1
    assert grouped["ETHUSDT"]["win_rate"] == 1.0


def test_time_bucket_keys() -> None:
    ts = datetime(2024, 1, 3, 12, 0, tzinfo=UTC)  # Wednesday, ISO week 1 of 2024
    assert r_metrics.day_key(ts) == "2024-01-03"
    assert r_metrics.week_key(ts) == "2024-W01"
    assert r_metrics.month_key(ts) == "2024-01"


def test_iso_week_crosses_calendar_year() -> None:
    # 2025-12-29 is Monday of ISO week 1 of 2026 (the ISO year differs from the calendar year).
    ts = datetime(2025, 12, 29, tzinfo=UTC)
    assert r_metrics.week_key(ts) == "2026-W01"


def test_metrics_report_groups_all_requested_dimensions() -> None:
    recs = [
        _rec(1.0, symbol="BTCUSDT", strategy="rsp", side="long",
             ts=datetime(2024, 1, 1, tzinfo=UTC)),
        _rec(-1.0, symbol="ETHUSDT", strategy="cbr", side="short",
             ts=datetime(2024, 2, 5, tzinfo=UTC)),
    ]
    report = r_metrics.metrics_report(recs)
    assert report["n"] == 2
    for dim in ("by_symbol", "by_strategy", "by_side", "by_day", "by_week", "by_month"):
        assert dim in report and len(report[dim]) == 2  # two distinct values in each dimension
    assert report["overall"]["expectancy_r"] == 0.0  # (1 - 1)/2
