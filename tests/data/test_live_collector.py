"""LiveDataCollector persists confirmed WS klines (idempotent) and tracks freshness."""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config, make_settings

from crypto_trading_bot.data.live_collector import LiveDataCollector
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, Timeframe
from crypto_trading_bot.exchange.bybit.websocket import BybitPublicWebSocket, kline_topic

_TOPIC = kline_topic("ETHUSDT", Timeframe.m1)


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'collector.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def _frame(close: str) -> str:
    return json.dumps(
        {
            "topic": _TOPIC,
            "data": [
                {
                    "start": 1_700_000_000_000,
                    "interval": "1",
                    "open": "3000", "high": "3015", "low": "2995", "close": close,
                    "volume": "12.5", "turnover": "37500", "confirm": True,
                }
            ],
        }
    )


class _Fake:
    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)

    def send(self, m: str) -> None: ...
    def recv(self) -> str:
        return self.messages.pop(0) if self.messages else ""
    def close(self) -> None: ...


def test_collector_persists_confirmed_kline(fresh_db: Database) -> None:
    settings = make_settings()
    ws = BybitPublicWebSocket(
        transport_factory=lambda url: _Fake([_frame("3010")]), ping_interval=999
    )
    collector = LiveDataCollector(fresh_db, settings, websocket=ws)
    collector.run([("ETHUSDT", Timeframe.m1)], stop=lambda: collector.persisted >= 1)

    assert collector.persisted == 1
    assert ("ETHUSDT", str(Timeframe.m1)) in collector.last_seen
    with fresh_db.session() as session:
        row = MarketKlineRepository(session).find(
            Exchange.bybit, "ETHUSDT", Timeframe.m1, collector.last_seen[("ETHUSDT", "1m")]
        )
        assert row is not None and row.close == Decimal("3010")


def test_collector_upsert_is_idempotent(fresh_db: Database) -> None:
    # The same bar arriving twice (e.g. after a reconnect) updates, never duplicates.
    settings = make_settings()
    frames = [_frame("3010"), _frame("3005")]  # same open_time, revised close (within high/low)
    ws = BybitPublicWebSocket(transport_factory=lambda url: _Fake(frames), ping_interval=999)
    collector = LiveDataCollector(fresh_db, settings, websocket=ws)
    collector.run([("ETHUSDT", Timeframe.m1)], stop=lambda: collector.persisted >= 2)

    with fresh_db.session() as session:
        rows = MarketKlineRepository(session).get_range(Exchange.bybit, "ETHUSDT", Timeframe.m1)
    assert len(rows) == 1 and rows[0].close == Decimal("3005")  # one row, latest value
