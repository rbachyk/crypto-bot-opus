"""Decimal-safe and JSON column types.

``DecimalType`` is the single column type used for all money, price, quantity,
fee, P&L, and risk values. It preserves :class:`decimal.Decimal` exactly on every
backend:

* On PostgreSQL it is a ``NUMERIC(precision, scale)`` column (exact decimal).
* On SQLite it is stored as plain text (``VARCHAR``) and round-tripped through
  ``Decimal``, sidestepping SQLite's lossy ``REAL`` numeric affinity.

Either way, a value written as ``Decimal`` is read back as an equal ``Decimal`` —
never a binary float — which is what the precision tests assert.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, DateTime, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator, TypeEngine

# Wide enough for crypto prices/quantities and aggregate P&L without overflow.
DEFAULT_PRECISION = 38
DEFAULT_SCALE = 18


def json_type() -> Any:
    """Fresh JSON column type (JSONB on PostgreSQL, JSON elsewhere)."""
    return JSON().with_variant(JSONB(), "postgresql")


# JSON on most backends; JSONB on PostgreSQL for indexing/efficiency.
JSON_TYPE = json_type()


class DecimalType(TypeDecorator[Decimal]):
    """Exact-decimal column type (NUMERIC on Postgres, text on SQLite)."""

    impl = Numeric
    cache_ok = True

    def __init__(self, precision: int = DEFAULT_PRECISION, scale: int = DEFAULT_SCALE) -> None:
        self.decimal_precision = precision
        self.decimal_scale = scale
        super().__init__(precision=precision, scale=scale, asdecimal=True)

    def load_dialect_impl(self, dialect: Any) -> TypeEngine[Any]:
        if dialect.name == "sqlite":
            # Store as text to avoid SQLite's float coercion of NUMERIC columns.
            return dialect.type_descriptor(String(80))
        return dialect.type_descriptor(
            Numeric(self.decimal_precision, self.decimal_scale, asdecimal=True)
        )

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
        if dialect.name == "sqlite":
            # Fixed-point string (no scientific notation) preserves all digits.
            return format(dec, "f")
        return dec

    def process_result_value(self, value: Any, dialect: Any) -> Decimal | None:
        if value is None:
            return None
        return value if isinstance(value, Decimal) else Decimal(str(value))


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetime that stays UTC-aware on every backend.

    SQLite does not preserve ``tzinfo`` and returns naive datetimes; this type
    re-attaches UTC on read and normalizes to UTC on write, so market-data
    timestamps are always timezone-aware UTC (and naive inputs are rejected).
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> TypeEngine[Any]:
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"Expected datetime, got {type(value).__name__}")
        if value.tzinfo is None:
            raise ValueError("Naive datetime is not allowed; timestamps must be UTC-aware")
        return value.astimezone(UTC)

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
