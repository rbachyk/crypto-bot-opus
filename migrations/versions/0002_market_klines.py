"""market klines (public market data)

Revision ID: 0002_market_klines
Revises: 0001_initial
Create Date: 2026-06-13

Adds the ``market_klines`` table for normalized public OHLCV data (Phase 3).
Decimal columns use ``DecimalType`` (NUMERIC on PostgreSQL, lossless text on
SQLite). The natural key ``(exchange, symbol, timeframe, open_time)`` is unique so
duplicate klines are handled deterministically.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, UTCDateTime, json_type

# revision identifiers, used by Alembic.
revision: str = "0002_market_klines"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "market_klines",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("timeframe", sa.String(8), nullable=False),
        sa.Column("open_time", UTCDateTime(), nullable=False),
        sa.Column("close_time", UTCDateTime(), nullable=False),
        sa.Column("open", DecimalType(), nullable=False),
        sa.Column("high", DecimalType(), nullable=False),
        sa.Column("low", DecimalType(), nullable=False),
        sa.Column("close", DecimalType(), nullable=False),
        sa.Column("volume", DecimalType(), nullable=False),
        sa.Column("turnover", DecimalType()),
        sa.Column("source", json_type()),
        sa.UniqueConstraint(
            "exchange", "symbol", "timeframe", "open_time", name="uq_market_klines_natural_key"
        ),
    )
    op.create_index("ix_market_klines_bot_instance_id", "market_klines", ["bot_instance_id"])
    op.create_index(
        "ix_market_klines_series",
        "market_klines",
        ["exchange", "symbol", "timeframe", "open_time"],
    )


def downgrade() -> None:
    op.drop_table("market_klines")
