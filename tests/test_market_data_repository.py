"""Market-data storage: store/read, deterministic dedupe, instance id, types."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.domain.market_data import Exchange, Timeframe
from tests.conftest import make_kline

INSTANCE = "opus"
MIN = 60_000


def test_store_and_read_back(session: Session) -> None:
    repo = MarketKlineRepository(session)
    kline = make_kline(open_ms=0, open="2500.123456789012345678")
    _row, created = repo.upsert(kline, bot_instance_id=INSTANCE)
    assert created is True

    rows = repo.get_range(Exchange.bybit, "ETHUSDT", Timeframe.m1)
    assert len(rows) == 1
    stored = rows[0]
    assert stored.bot_instance_id == INSTANCE
    assert stored.exchange == "bybit"
    assert stored.timeframe == "1m"
    # Decimal precision preserved.
    assert isinstance(stored.open, Decimal)
    assert stored.open == Decimal("2500.123456789012345678")
    # Timestamp is timezone-aware UTC after the round trip.
    assert stored.open_time.tzinfo is not None
    assert stored.open_time == kline.open_time


def test_duplicate_upsert_is_idempotent(session: Session) -> None:
    repo = MarketKlineRepository(session)
    kline = make_kline(open_ms=0)
    repo.upsert(kline, bot_instance_id=INSTANCE)
    _, created_again = repo.upsert(kline, bot_instance_id=INSTANCE)

    assert created_again is False
    assert repo.count(Exchange.bybit, "ETHUSDT", Timeframe.m1) == 1


def test_upsert_many_counts_inserts_and_updates(session: Session) -> None:
    repo = MarketKlineRepository(session)
    batch = [make_kline(open_ms=i * MIN) for i in range(5)]
    first = repo.upsert_many(batch, bot_instance_id=INSTANCE)
    assert first.inserted == 5
    assert first.updated == 0

    # Re-ingesting the same window plus one new candle: 5 updates + 1 insert.
    extended = [*batch, make_kline(open_ms=5 * MIN)]
    second = repo.upsert_many(extended, bot_instance_id=INSTANCE)
    assert second.updated == 5
    assert second.inserted == 1
    assert repo.count(Exchange.bybit, "ETHUSDT", Timeframe.m1) == 6


def test_get_range_is_time_filtered_and_ordered(session: Session) -> None:
    repo = MarketKlineRepository(session)
    klines = [make_kline(open_ms=i * MIN) for i in range(5)]
    repo.upsert_many(klines, bot_instance_id=INSTANCE)

    from crypto_trading_bot.domain.market_data import utc_from_millis

    window = repo.get_range(
        Exchange.bybit,
        "ETHUSDT",
        Timeframe.m1,
        start=utc_from_millis(1 * MIN),
        end=utc_from_millis(3 * MIN),
    )
    times = [r.open_time for r in window]
    assert times == sorted(times)
    assert len(window) == 3  # minutes 1, 2, 3


def test_latest_returns_most_recent(session: Session) -> None:
    repo = MarketKlineRepository(session)
    repo.upsert_many([make_kline(open_ms=i * MIN) for i in range(3)], bot_instance_id=INSTANCE)
    latest = repo.latest(Exchange.bybit, "ETHUSDT", Timeframe.m1)
    assert latest is not None
    assert latest.open_time == make_kline(open_ms=2 * MIN).open_time
