"""Candle source adapters: fixture (dict/JSON) and repository paths."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.sources import (
    klines_from_dicts,
    klines_from_repository,
    load_klines_from_json,
)
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.domain.market_data import Exchange, Timeframe
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline

MIN = 60_000


def test_klines_from_dicts_maps_fields() -> None:
    rows: list[dict[str, Any]] = [
        {
            "exchange": "bybit",
            "symbol": "ETHUSDT",
            "timeframe": "1m",
            "open_time": 0,
            "open": "100",
            "high": "101",
            "low": "99",
            "close": "100.5",
            "volume": "12.5",
        },
        {
            "exchange": "bybit",
            "symbol": "ETHUSDT",
            "timeframe": "1m",
            "open_time": "1970-01-01T00:01:00+00:00",
            "open": "100.5",
            "high": "102",
            "low": "100",
            "close": "101",
            "volume": "8",
        },
    ]
    klines = klines_from_dicts(rows)
    assert len(klines) == 2
    assert klines[0].open == Decimal("100")
    assert klines[0].close_time == klines[1].open_time  # close = open + 1 interval
    assert klines[0].open_time.tzinfo is not None


def test_load_klines_from_json_and_backtest(tmp_path: Path) -> None:
    rows: list[dict[str, Any]] = [
        {
            "symbol": "ETHUSDT",
            "timeframe": "1m",
            "open_time": i * MIN,
            "open": str(100 + i),
            "high": str(105 + i),
            "low": str(95 + i),
            "close": str(100 + i),
            "volume": "1",
        }
        for i in range(8)
    ]
    path = tmp_path / "candles.json"
    path.write_text(json.dumps(rows))

    klines = load_klines_from_json(path)
    assert len(klines) == 8
    # The fixture path produces the same validated Kline type the engine consumes.
    result = BacktestEngine(MovingAverageTrendPullback(fast_period=2, slow_period=4)).run(klines)
    assert result.candle_count == 8


def test_klines_from_repository(session: Session) -> None:
    repo = MarketKlineRepository(session)
    repo.upsert_many([make_kline(open_ms=i * MIN) for i in range(4)], bot_instance_id="opus")
    klines = klines_from_repository(repo, Exchange.bybit, "ETHUSDT", Timeframe.m1)
    assert len(klines) == 4
    assert [k.open_time for k in klines] == sorted(k.open_time for k in klines)
