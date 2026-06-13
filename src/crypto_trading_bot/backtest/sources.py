"""Candle source adapters for the backtester.

The backtester consumes domain :class:`Kline` objects. They can come from the
Phase 3 persistence layer (stored, deterministically replayable) or, when storage
is empty/unavailable, from a fixture file — a clean fallback that does **not** weaken
the Phase 3 design (same validated `Kline` type, same UTC/Decimal guarantees).
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_trading_bot.domain.market_data import (
    Exchange,
    Kline,
    Timeframe,
    utc_from_millis,
)


def klines_from_repository(
    repository: Any,
    exchange: Exchange | str,
    symbol: str,
    timeframe: Timeframe | str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Kline]:
    """Load deterministically-ordered domain klines from a MarketKlineRepository."""
    return list(repository.get_range_domain(exchange, symbol, timeframe, start=start, end=end))


def _parse_open_time(value: Any) -> datetime:
    if isinstance(value, int):
        return utc_from_millis(value)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed
    raise ValueError(f"Unsupported open_time value: {value!r}")


def klines_from_dicts(rows: list[dict[str, Any]]) -> list[Kline]:
    """Build validated klines from plain dict rows (fixture path).

    Each row needs: ``exchange``, ``symbol``, ``timeframe``, ``open_time`` (epoch ms
    or ISO-8601), and ``open``/``high``/``low``/``close``/``volume``. Optional:
    ``close_time``, ``turnover``, ``source``.
    """
    klines: list[Kline] = []
    for row in rows:
        timeframe = Timeframe.from_string(str(row["timeframe"]))
        open_time = _parse_open_time(row["open_time"])
        if "close_time" in row and row["close_time"] is not None:
            close_time = _parse_open_time(row["close_time"])
        else:
            close_time = utc_from_millis(int(open_time.timestamp() * 1000) + timeframe.milliseconds)
        klines.append(
            Kline(
                exchange=Exchange(str(row.get("exchange", "bybit"))),
                symbol=str(row["symbol"]),
                timeframe=timeframe,
                open_time=open_time,
                close_time=close_time,
                open=Decimal(str(row["open"])),
                high=Decimal(str(row["high"])),
                low=Decimal(str(row["low"])),
                close=Decimal(str(row["close"])),
                volume=Decimal(str(row["volume"])),
                turnover=(
                    Decimal(str(row["turnover"])) if row.get("turnover") is not None else None
                ),
                source=row.get("source"),
            )
        )
    return klines


def load_klines_from_json(path: str | Path) -> list[Kline]:
    """Load klines from a JSON file containing a list of rows (see klines_from_dicts)."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, list):
        raise ValueError("Fixture JSON must be a list of kline rows")
    return klines_from_dicts(data)
