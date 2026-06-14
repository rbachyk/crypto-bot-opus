"""Out-of-sample / walk-forward foundation (Phase 10).

**Chronological splits only** — never shuffle a time series for validation. The
strategy is stateless (`evaluate(history)`), so each segment is backtested
independently. This is a *foundation*: a single in-sample/out-of-sample split plus
expanding-window walk-forward folds. A full research harness (purged/embargoed
walk-forward, combinatorial CV) is **planned**.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine, BacktestResult
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.strategies.base import Strategy

StrategyFactory = Callable[[], Strategy]


def _assert_chronological(candles: Sequence[Kline]) -> None:
    previous: datetime | None = None
    for c in candles:
        if previous is not None and c.open_time <= previous:
            raise ValueError("candles must be strictly chronological (no shuffling)")
        previous = c.open_time


def chronological_split(
    candles: Sequence[Kline], train_frac: float = 0.7
) -> tuple[list[Kline], list[Kline]]:
    """Split candles in time order into (train, test). No random shuffling."""
    if not 0 < train_frac < 1:
        raise ValueError("train_frac must be in (0, 1)")
    _assert_chronological(candles)
    split = int(len(candles) * train_frac)
    return list(candles[:split]), list(candles[split:])


def walk_forward_windows(
    candles: Sequence[Kline], n_splits: int, *, min_train_frac: float = 0.4
) -> list[tuple[list[Kline], list[Kline]]]:
    """Expanding-window walk-forward folds (chronological).

    Each fold trains on all data up to the fold boundary and tests on the next
    contiguous segment.
    """
    if n_splits < 1:
        raise ValueError("n_splits must be >= 1")
    _assert_chronological(candles)
    n = len(candles)
    start = int(n * min_train_frac)
    segment = max(1, (n - start) // n_splits)
    windows: list[tuple[list[Kline], list[Kline]]] = []
    for i in range(n_splits):
        train_end = start + i * segment
        test_end = n if i == n_splits - 1 else min(n, start + (i + 1) * segment)
        if train_end >= n or train_end >= test_end:
            break
        windows.append((list(candles[:train_end]), list(candles[train_end:test_end])))
    return windows


@dataclass(frozen=True)
class OutOfSampleReport:
    split_index: int
    split_time: str | None
    train_candles: int
    test_candles: int
    in_sample: BacktestResult
    out_of_sample: BacktestResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "split_index": self.split_index,
            "split_time": self.split_time,
            "train_candles": self.train_candles,
            "test_candles": self.test_candles,
            "in_sample": _summary(self.in_sample),
            "out_of_sample": _summary(self.out_of_sample),
        }


def _summary(result: BacktestResult) -> dict[str, Any]:
    m = result.metrics
    return {
        "config_version": result.config_version,
        "trade_count": m.trade_count,
        "net_profit": m.to_dict()["net_profit"],
        "expectancy": m.to_dict()["expectancy"],
        "expectancy_r": m.to_dict()["expectancy_r"],
        "profit_factor": m.to_dict()["profit_factor"],
        "max_drawdown": m.to_dict()["max_drawdown"],
        "win_rate": m.to_dict()["win_rate"],
    }


def out_of_sample_report(
    candles: Sequence[Kline],
    strategy_factory: StrategyFactory,
    *,
    train_frac: float = 0.7,
    cost_model: ConservativeCostModel | None = None,
    config: BacktestConfig | None = None,
) -> OutOfSampleReport:
    """Run an in-sample (train) and out-of-sample (test) backtest, chronologically."""
    train, test = chronological_split(candles, train_frac)
    in_sample = BacktestEngine(strategy_factory(), cost_model=cost_model, config=config).run(train)
    out_of_sample = BacktestEngine(strategy_factory(), cost_model=cost_model, config=config).run(
        test
    )
    split_time = test[0].open_time.isoformat() if test else None
    return OutOfSampleReport(
        split_index=len(train),
        split_time=split_time,
        train_candles=len(train),
        test_candles=len(test),
        in_sample=in_sample,
        out_of_sample=out_of_sample,
    )
