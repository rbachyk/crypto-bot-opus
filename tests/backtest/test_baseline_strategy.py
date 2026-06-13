"""Baseline strategy: deterministic signals, warmup, long/short, stop/target."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.strategies.base import SignalType
from crypto_trading_bot.strategies.baseline import (
    MovingAverageTrendPullback,
    simple_moving_average,
)
from tests.conftest import make_kline

MIN = 60_000


def _series(closes: list[str]) -> list:
    return [
        make_kline(open_ms=i * MIN, open=c, high=c, low=c, close=c) for i, c in enumerate(closes)
    ]


def test_sma_is_decimal_exact() -> None:
    assert simple_moving_average([Decimal("1"), Decimal("2"), Decimal("3")], 2) == Decimal("2.5")


def test_warmup_blocks_early_signals() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5)
    assert strat.warmup == 5
    assert strat.evaluate(_series(["100", "100", "100"])).type is SignalType.flat


def test_long_signal_on_uptrend_pullback() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5, stop_pct=Decimal("0.01"))
    # Rising series so fast SMA > slow SMA, then a final close that dips below fast SMA.
    closes = ["100", "102", "104", "106", "108", "101"]
    signal = strat.evaluate(_series(closes))
    assert signal.type is SignalType.long
    assert signal.stop_loss == Decimal("101") * Decimal("0.99")
    assert signal.take_profit == Decimal("101") * Decimal("1.02")  # rr=2 default


def test_short_signal_on_downtrend_pullback() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5, stop_pct=Decimal("0.01"))
    # Falling series so fast SMA < slow SMA, then a final close that pops above fast SMA.
    closes = ["108", "106", "104", "102", "100", "107"]
    signal = strat.evaluate(_series(closes))
    assert signal.type is SignalType.short


def test_signals_are_deterministic() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5)
    closes = ["100", "102", "104", "106", "108", "101"]
    s1 = strat.evaluate(_series(closes))
    s2 = strat.evaluate(_series(closes))
    assert s1 == s2


def test_short_can_be_disabled() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5, allow_short=False)
    closes = ["108", "106", "104", "102", "100", "107"]
    assert strat.evaluate(_series(closes)).type is SignalType.flat


def test_invalid_params_rejected() -> None:
    import pytest

    with pytest.raises(ValueError):
        MovingAverageTrendPullback(fast_period=30, slow_period=10)
