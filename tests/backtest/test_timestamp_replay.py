"""Timestamp-aligned replay: different start dates, gaps, and warmup activation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.backtest.timestamp_replay import TimestampReplay
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _k(symbol: str, i: int) -> Kline:
    t = _T0 + timedelta(hours=i)
    return Kline(
        exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.h1,
        open_time=t, close_time=t + timedelta(hours=1),
        open=D("100"), high=D("101"), low=D("99"), close=D("100"), volume=D("1"),
    )


def test_timeline_is_the_sorted_union_of_open_times() -> None:
    # ETH starts at hour 0, BTC starts later at hour 2 → the union covers both, in order.
    eth = [_k("ETHUSDT", i) for i in range(4)]
    btc = [_k("BTCUSDT", i) for i in range(2, 6)]
    replay = TimestampReplay({"ETHUSDT": eth, "BTCUSDT": btc}, warmup_bars=1)
    tl = replay.timeline()
    assert tl == sorted(tl)
    assert tl[0] == _T0 and tl[-1] == _T0 + timedelta(hours=5)
    assert len(tl) == 6


def test_different_start_dates_are_not_misaligned() -> None:
    # At hour 0 only ETH has a candle; BTC must not appear until its own first candle (hour 2).
    eth = [_k("ETHUSDT", i) for i in range(4)]
    btc = [_k("BTCUSDT", i) for i in range(2, 6)]
    replay = TimestampReplay({"ETHUSDT": eth, "BTCUSDT": btc}, warmup_bars=1)
    steps = {s.timestamp: s for s in replay.steps()}
    assert set(steps[_T0].active) == {"ETHUSDT"}  # BTC absent at hour 0
    assert "BTCUSDT" in steps[_T0 + timedelta(hours=2)].active  # BTC appears at its first candle
    # A symbol's candle_at is None where it has no bar (no index-borrowing from another symbol).
    assert replay.candle_at("BTCUSDT", _T0) is None


def test_warmup_gates_activation() -> None:
    eth = [_k("ETHUSDT", i) for i in range(5)]
    replay = TimestampReplay({"ETHUSDT": eth}, warmup_bars=3)
    # Not active until the 3rd candle (1-based count >= 3), i.e. hour 2.
    assert not replay.is_active("ETHUSDT", _T0)
    assert not replay.is_active("ETHUSDT", _T0 + timedelta(hours=1))
    assert replay.is_active("ETHUSDT", _T0 + timedelta(hours=2))
    step0 = next(s for s in replay.steps() if s.timestamp == _T0)
    assert "ETHUSDT" in step0.warming_up and "ETHUSDT" not in step0.active


def test_gaps_are_detected_and_do_not_break_replay() -> None:
    # Missing hour 2: candles at 0,1,3,4 → one gap of 1 missing bar between 1 and 3.
    eth = [_k("ETHUSDT", i) for i in (0, 1, 3, 4)]
    replay = TimestampReplay({"ETHUSDT": eth}, warmup_bars=1)
    gaps = replay.gaps("ETHUSDT")
    assert len(gaps) == 1
    assert gaps[0].missing_bars == 1
    assert gaps[0].previous_open == _T0 + timedelta(hours=1)
    assert gaps[0].next_open == _T0 + timedelta(hours=3)
    # The replay still yields a step for every present candle (the gap timestamp simply has none).
    assert len(list(replay.steps())) == 4


def test_history_until_and_next_candle() -> None:
    eth = [_k("ETHUSDT", i) for i in range(4)]
    replay = TimestampReplay({"ETHUSDT": eth}, warmup_bars=1)
    hist = replay.history_until("ETHUSDT", _T0 + timedelta(hours=1))
    assert [k.open_time for k in hist] == [_T0, _T0 + timedelta(hours=1)]
    nxt = replay.next_candle("ETHUSDT", _T0 + timedelta(hours=1))
    assert nxt is not None and nxt.open_time == _T0 + timedelta(hours=2)
    assert replay.next_candle("ETHUSDT", _T0 + timedelta(hours=3)) is None  # nothing after the last
