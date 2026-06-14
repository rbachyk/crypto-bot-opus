"""Out-of-sample / walk-forward foundation — chronological only."""

from __future__ import annotations

import pytest

from crypto_trading_bot.backtest.walkforward import (
    chronological_split,
    out_of_sample_report,
    walk_forward_windows,
)
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline

MIN = 60_000


def _series(n: int) -> list:
    return [
        make_kline(
            open_ms=i * MIN,
            open=str(100 + i),
            high=str(105 + i),
            low=str(95 + i),
            close=str(100 + i),
        )
        for i in range(n)
    ]


def test_split_is_chronological() -> None:
    candles = _series(20)
    train, test = chronological_split(candles, train_frac=0.7)
    assert len(train) == 14 and len(test) == 6
    # Every train candle precedes every test candle (no shuffling).
    assert train[-1].open_time < test[0].open_time
    assert [c.open_time for c in train + test] == [c.open_time for c in candles]


def test_split_rejects_out_of_order_series() -> None:
    candles = _series(10)
    shuffled = [candles[5], candles[0], *candles[1:5], *candles[6:]]
    with pytest.raises(ValueError, match="chronological"):
        chronological_split(shuffled)


def test_walk_forward_windows_expand_and_stay_ordered() -> None:
    candles = _series(40)
    windows = walk_forward_windows(candles, n_splits=3, min_train_frac=0.4)
    assert len(windows) == 3
    for train, test in windows:
        assert train and test
        assert train[-1].open_time < test[0].open_time  # train precedes test
    # Expanding: later folds have >= earlier train sizes.
    assert windows[0][0][-1].open_time <= windows[-1][0][-1].open_time


def test_out_of_sample_report_structure() -> None:
    candles = _series(40)
    report = out_of_sample_report(
        candles, lambda: MovingAverageTrendPullback(fast_period=2, slow_period=4), train_frac=0.6
    )
    d = report.to_dict()
    assert d["train_candles"] == 24 and d["test_candles"] == 16
    assert d["split_time"] is not None
    assert "config_version" in d["in_sample"] and "config_version" in d["out_of_sample"]
    # Same config used for both halves.
    assert d["in_sample"]["config_version"] == d["out_of_sample"]["config_version"]


def test_invalid_train_frac_rejected() -> None:
    with pytest.raises(ValueError):
        chronological_split(_series(10), train_frac=1.5)
