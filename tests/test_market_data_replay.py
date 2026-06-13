"""Deterministic replay: pure sequence and DB-backed replayer."""

from __future__ import annotations

import random

from sqlalchemy.orm import Session

from crypto_trading_bot.data.replay import MarketDataReplayer, deterministic_sequence
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.domain.market_data import Exchange, Timeframe
from tests.conftest import make_kline

INSTANCE = "opus"
MIN = 60_000


def test_deterministic_sequence_is_order_independent() -> None:
    klines = [make_kline(open_ms=i * MIN) for i in range(10)]
    shuffled = klines[:]
    random.Random(1).shuffle(shuffled)
    reshuffled = klines[:]
    random.Random(2).shuffle(reshuffled)

    seq_a = deterministic_sequence(shuffled)
    seq_b = deterministic_sequence(reshuffled)
    assert seq_a == seq_b
    assert [k.open_time for k in seq_a] == [k.open_time for k in klines]


def test_db_replay_is_deterministic(session: Session) -> None:
    repo = MarketKlineRepository(session)
    klines = [make_kline(open_ms=i * MIN) for i in range(6)]
    # Insert out of order to prove ordering is by stored open_time, not insert order.
    for kline in [klines[3], klines[0], klines[5], klines[1], klines[4], klines[2]]:
        repo.upsert(kline, bot_instance_id=INSTANCE)

    replayer = MarketDataReplayer(repo)
    first = replayer.sequence(Exchange.bybit, "ETHUSDT", Timeframe.m1)
    second = replayer.sequence(Exchange.bybit, "ETHUSDT", Timeframe.m1)

    assert [k.open_time for k in first] == [k.open_time for k in klines]
    assert first == second  # byte-for-byte identical across runs


def test_replay_window_is_bounded(session: Session) -> None:
    repo = MarketKlineRepository(session)
    klines = [make_kline(open_ms=i * MIN) for i in range(6)]
    repo.upsert_many(klines, bot_instance_id=INSTANCE)

    from crypto_trading_bot.domain.market_data import utc_from_millis

    replayer = MarketDataReplayer(repo)
    windowed = replayer.sequence(
        Exchange.bybit,
        "ETHUSDT",
        Timeframe.m1,
        start=utc_from_millis(2 * MIN),
        end=utc_from_millis(4 * MIN),
    )
    assert [k.open_time for k in windowed] == [
        utc_from_millis(2 * MIN),
        utc_from_millis(3 * MIN),
        utc_from_millis(4 * MIN),
    ]
