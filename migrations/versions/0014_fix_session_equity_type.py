"""fix trading_sessions equity columns to DecimalType (NUMERIC on Postgres)

Revision ID: 0014_fix_session_equity_type
Revises: 0013_experiments_paused
Create Date: 2026-06-19

Migration 0012 created ``trading_sessions.starting_equity`` / ``ending_equity`` as ``String`` —
harmless on SQLite (DecimalType is text there) but wrong on Postgres, where DecimalType is
NUMERIC. The model/ORM then errors reading the VARCHAR columns (``Unknown PG numeric type: 1043``).
This converts them to NUMERIC. SQLite needs no change (already text), so it's a no-op there.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType

revision: str = "0014_fix_session_equity_type"
down_revision: str | None = "0013_experiments_paused"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return  # DecimalType is already text on SQLite — nothing to fix
    for col in ("starting_equity", "ending_equity"):
        op.alter_column(
            "trading_sessions",
            col,
            type_=DecimalType(),
            existing_type=sa.String(),
            postgresql_using=f"{col}::numeric",
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    for col in ("starting_equity", "ending_equity"):
        op.alter_column(
            "trading_sessions",
            col,
            type_=sa.String(),
            existing_type=DecimalType(),
            postgresql_using=f"{col}::text",
        )
