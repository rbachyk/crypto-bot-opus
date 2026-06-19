"""trading sessions + session_id on operational records

Revision ID: 0012_trading_sessions
Revises: 0011_experiment_progress
Create Date: 2026-06-19

Adds the ``trading_sessions`` table (one row per paper/shadow/demo/live run) and a ``session_id``
tag on every operational record, so a run's analytics are isolated and backtest/paper/demo/live
data never mix.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType

revision: str = "0012_trading_sessions"
down_revision: str | None = "0011_experiment_progress"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Operational tables that belong to a trading run and get a session_id tag.
_TAGGED = (
    "orders",
    "fills",
    "positions",
    "closed_trades",
    "strategy_signals",
    "strategy_decisions",
    "risk_decisions",
    "account_snapshots",
)


def upgrade() -> None:
    op.create_table(
        "trading_sessions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("session_id", sa.String(32), nullable=False),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("label", sa.String(120)),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("strategy_name", sa.String(64)),
        sa.Column("strategy_version", sa.String(32)),
        sa.Column("config_version", sa.String(32)),
        sa.Column("symbols", sa.JSON()),
        sa.Column("timeframe", sa.String(8)),
        sa.Column("starting_equity", DecimalType()),
        sa.Column("ending_equity", DecimalType()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("notes", sa.String(512)),
    )
    op.create_index("ix_trading_sessions_bot_instance_id", "trading_sessions", ["bot_instance_id"])
    op.create_index(
        "ix_trading_sessions_session_id", "trading_sessions", ["session_id"], unique=True
    )
    op.create_index("ix_trading_sessions_trading_mode", "trading_sessions", ["trading_mode"])
    op.create_index("ix_trading_sessions_status", "trading_sessions", ["status"])

    for table in _TAGGED:
        op.add_column(table, sa.Column("session_id", sa.String(32)))
        op.create_index(f"ix_{table}_session_id", table, ["session_id"])


def downgrade() -> None:
    for table in _TAGGED:
        op.drop_index(f"ix_{table}_session_id", table_name=table)
        op.drop_column(table, "session_id")
    op.drop_index("ix_trading_sessions_status", table_name="trading_sessions")
    op.drop_index("ix_trading_sessions_trading_mode", table_name="trading_sessions")
    op.drop_index("ix_trading_sessions_session_id", table_name="trading_sessions")
    op.drop_index("ix_trading_sessions_bot_instance_id", table_name="trading_sessions")
    op.drop_table("trading_sessions")
