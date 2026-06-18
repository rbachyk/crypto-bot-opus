"""Market-data domain types (framework-agnostic, no I/O).

Phase 3 ingests **public** market data only. These types model a normalized OHLCV
kline and the small set of errors the ingestion path can raise. They contain no
exchange credentials, place no orders, and make no trading decisions.

All timestamps are timezone-aware UTC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

# --------------------------------------------------------------------------- errors


class MarketDataError(Exception):
    """Base class for market-data ingestion errors."""


class InvalidSymbolError(MarketDataError, ValueError):
    """Raised when a symbol is malformed or not in the allowed set."""


class InvalidTimeframeError(MarketDataError, ValueError):
    """Raised when a timeframe string does not map to a supported timeframe."""


# --------------------------------------------------------------------------- enums


class Exchange(StrEnum):
    bybit = "bybit"


class Timeframe(StrEnum):
    """Supported kline timeframes (Phase 3 scope)."""

    m1 = "1m"
    m5 = "5m"
    m15 = "15m"
    h1 = "1h"

    @property
    def milliseconds(self) -> int:
        return _TIMEFRAME_MS[self]

    @property
    def seconds(self) -> int:
        return self.milliseconds // 1000

    @property
    def bybit_interval(self) -> str:
        """Bybit v5 ``interval`` code for this timeframe."""
        return _TIMEFRAME_BYBIT[self]

    @classmethod
    def from_string(cls, value: str) -> Timeframe:
        try:
            return cls(value)
        except ValueError as exc:
            allowed = ", ".join(t.value for t in cls)
            raise InvalidTimeframeError(
                f"Unsupported timeframe {value!r}; allowed: {allowed}"
            ) from exc

    @classmethod
    def from_bybit_interval(cls, code: str) -> Timeframe:
        for tf, c in _TIMEFRAME_BYBIT.items():
            if c == code:
                return tf
        raise InvalidTimeframeError(f"Unknown Bybit interval code {code!r}")


_TIMEFRAME_MS = {
    Timeframe.m1: 60_000,
    Timeframe.m5: 300_000,
    Timeframe.m15: 900_000,
    Timeframe.h1: 3_600_000,
}

_TIMEFRAME_BYBIT = {
    Timeframe.m1: "1",
    Timeframe.m5: "5",
    Timeframe.m15: "15",
    Timeframe.h1: "60",
}


# --------------------------------------------------------------------- validation

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{5,20}$")


def validate_symbol(symbol: str, *, allowed: set[str] | None = None) -> str:
    """Validate and normalize a trading symbol.

    Rejects malformed symbols always, and (when ``allowed`` is given) symbols
    outside the configured allow-set. Returns the normalized (upper-cased) symbol.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        raise InvalidSymbolError("Symbol must be a non-empty string")
    normalized = symbol.strip().upper()
    if not _SYMBOL_RE.match(normalized):
        raise InvalidSymbolError(f"Malformed symbol: {symbol!r}")
    if allowed is not None and normalized not in allowed:
        raise InvalidSymbolError(f"Symbol {normalized!r} not in allowed set: {sorted(allowed)}")
    return normalized


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as timezone-aware UTC, rejecting naive datetimes."""
    if value.tzinfo is None:
        raise ValueError("Naive datetime is not allowed; timestamps must be UTC-aware")
    return value.astimezone(UTC)


def utc_from_millis(millis: int) -> datetime:
    """Convert epoch milliseconds to a timezone-aware UTC datetime."""
    return datetime.fromtimestamp(millis / 1000, tz=UTC)


# ------------------------------------------------------------------------- kline


@dataclass(frozen=True)
class Kline:
    """A normalized OHLCV candle for one symbol/timeframe on one exchange.

    Immutable and self-validating so that a stored sequence is deterministic and
    internally consistent. ``open_time`` is the start of the candle; ``close_time``
    is exactly one timeframe interval later.
    """

    exchange: Exchange
    symbol: str
    timeframe: Timeframe
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    turnover: Decimal | None = None
    source: dict[str, Any] | None = field(default=None)

    def __post_init__(self) -> None:
        object.__setattr__(self, "open_time", ensure_utc(self.open_time))
        object.__setattr__(self, "close_time", ensure_utc(self.close_time))
        if self.close_time <= self.open_time:
            raise ValueError("close_time must be after open_time")
        for name in ("open", "high", "low", "close"):
            price = getattr(self, name)
            if not isinstance(price, Decimal):
                raise TypeError(f"{name} must be Decimal, got {type(price).__name__}")
            if price <= 0:
                raise ValueError(f"{name} must be positive")
        if self.volume < 0:
            raise ValueError("volume must be non-negative")
        if self.high < self.low:
            raise ValueError("high must be >= low")
        if self.high < max(self.open, self.close):
            raise ValueError("high must be >= open and close")
        if self.low > min(self.open, self.close):
            raise ValueError("low must be <= open and close")

    @property
    def natural_key(self) -> tuple[str, str, str, datetime]:
        """Deterministic identity used for de-duplication and upserts."""
        return (str(self.exchange), self.symbol, str(self.timeframe), self.open_time)


@dataclass(frozen=True)
class FundingRate:
    """A perpetual-futures funding rate settlement for one symbol/exchange.

    ``rate`` is the fraction paid at ``funding_time`` between longs and shorts: when
    positive, longs pay shorts (so a delta-neutral **short perp** collects it); when
    negative, shorts pay longs. ``interval_hours`` is the settlement interval (Bybit
    USDT perps are 8h). Immutable and self-validating for deterministic replay.
    """

    exchange: Exchange
    symbol: str
    funding_time: datetime
    rate: Decimal
    interval_hours: int = 8
    source: dict[str, Any] | None = field(default=None)

    def __post_init__(self) -> None:
        object.__setattr__(self, "funding_time", ensure_utc(self.funding_time))
        if not isinstance(self.rate, Decimal):
            raise TypeError(f"rate must be Decimal, got {type(self.rate).__name__}")
        if self.interval_hours <= 0:
            raise ValueError("interval_hours must be positive")

    @property
    def natural_key(self) -> tuple[str, str, datetime]:
        return (str(self.exchange), self.symbol, self.funding_time)
