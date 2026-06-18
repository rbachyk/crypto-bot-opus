"""Market-data persistence: map domain klines to/from the ORM with safe upserts.

De-duplication is deterministic: rows are keyed by
``(exchange, symbol, timeframe, open_time)`` (a DB unique constraint). Re-ingesting
the same candle updates it in place rather than inserting a duplicate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import MarketKline
from crypto_trading_bot.domain.market_data import (
    Exchange,
    Kline,
    Timeframe,
    ensure_utc,
)


@dataclass(frozen=True)
class UpsertResult:
    inserted: int = 0
    updated: int = 0

    @property
    def total(self) -> int:
        return self.inserted + self.updated


def kline_to_domain(row: MarketKline) -> Kline:
    """Convert an ORM row to an immutable, validated domain :class:`Kline`."""
    return Kline(
        exchange=Exchange(row.exchange),
        symbol=row.symbol,
        timeframe=Timeframe(row.timeframe),
        open_time=row.open_time,
        close_time=row.close_time,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        turnover=row.turnover,
        source=row.source,
    )


class MarketKlineRepository:
    """Read/write access to stored OHLCV klines."""

    def __init__(self, session: Session) -> None:
        self.session = session

    # -------------------------------------------------------------- internals
    @staticmethod
    def _row_kwargs(kline: Kline, bot_instance_id: str) -> dict[str, object]:
        return {
            "bot_instance_id": bot_instance_id,
            "exchange": str(kline.exchange),
            "symbol": kline.symbol,
            "timeframe": str(kline.timeframe),
            "open_time": kline.open_time,
            "close_time": kline.close_time,
            "open": kline.open,
            "high": kline.high,
            "low": kline.low,
            "close": kline.close,
            "volume": kline.volume,
            "turnover": kline.turnover,
            "source": kline.source,
        }

    def find(
        self, exchange: Exchange | str, symbol: str, timeframe: Timeframe | str, open_time: datetime
    ) -> MarketKline | None:
        stmt = select(MarketKline).where(
            MarketKline.exchange == str(exchange),
            MarketKline.symbol == symbol,
            MarketKline.timeframe == str(timeframe),
            MarketKline.open_time == ensure_utc(open_time),
        )
        return self.session.scalars(stmt).first()

    # ------------------------------------------------------------------ write
    def upsert(self, kline: Kline, *, bot_instance_id: str) -> tuple[MarketKline, bool]:
        """Insert ``kline`` or update the existing row with the same natural key.

        Returns ``(row, created)`` where ``created`` is True on insert.
        """
        existing = self.find(kline.exchange, kline.symbol, kline.timeframe, kline.open_time)
        if existing is None:
            row = MarketKline(**self._row_kwargs(kline, bot_instance_id))
            self.session.add(row)
            self.session.flush()
            return row, True

        existing.close_time = kline.close_time
        existing.open = kline.open
        existing.high = kline.high
        existing.low = kline.low
        existing.close = kline.close
        existing.volume = kline.volume
        existing.turnover = kline.turnover
        existing.source = kline.source
        self.session.flush()
        return existing, False

    def upsert_many(self, klines: list[Kline], *, bot_instance_id: str) -> UpsertResult:
        inserted = updated = 0
        for kline in klines:
            _, created = self.upsert(kline, bot_instance_id=bot_instance_id)
            if created:
                inserted += 1
            else:
                updated += 1
        return UpsertResult(inserted=inserted, updated=updated)

    # ------------------------------------------------------------------- read
    def get_range(
        self,
        exchange: Exchange | str,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> list[MarketKline]:
        stmt = select(MarketKline).where(
            MarketKline.exchange == str(exchange),
            MarketKline.symbol == symbol,
            MarketKline.timeframe == str(timeframe),
        )
        if start is not None:
            stmt = stmt.where(MarketKline.open_time >= ensure_utc(start))
        if end is not None:
            stmt = stmt.where(MarketKline.open_time <= ensure_utc(end))
        stmt = stmt.order_by(MarketKline.open_time.asc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.session.scalars(stmt).all())

    def get_range_domain(
        self,
        exchange: Exchange | str,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> list[Kline]:
        rows = self.get_range(exchange, symbol, timeframe, start=start, end=end, limit=limit)
        return [kline_to_domain(row) for row in rows]

    def latest(
        self, exchange: Exchange | str, symbol: str, timeframe: Timeframe | str
    ) -> MarketKline | None:
        stmt = (
            select(MarketKline)
            .where(
                MarketKline.exchange == str(exchange),
                MarketKline.symbol == symbol,
                MarketKline.timeframe == str(timeframe),
            )
            .order_by(MarketKline.open_time.desc())
            .limit(1)
        )
        return self.session.scalars(stmt).first()

    def count(
        self, exchange: Exchange | str, symbol: str, timeframe: Timeframe | str
    ) -> int:
        return len(self.get_range(exchange, symbol, timeframe))
