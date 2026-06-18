"""carry runs (dashboard-triggered paper carry backtests)

Revision ID: 0007_carry_runs
Revises: 0006_funding_and_carry
Create Date: 2026-06-18

Adds the ``carry_runs`` table holding dashboard-launched background carry runs (paper
strategy → risk → broker backtests): status, window, headline performance, and the full
result JSON, surfaced read-only on the dashboard.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, UTCDateTime, json_type

revision: str = "0007_carry_runs"
down_revision: str | None = "0006_funding_and_carry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "carry_runs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("window_start", UTCDateTime()),
        sa.Column("window_end", UTCDateTime()),
        sa.Column("started_at", UTCDateTime()),
        sa.Column("finished_at", UTCDateTime()),
        sa.Column("events", sa.Integer(), nullable=False),
        sa.Column("opened", sa.Integer(), nullable=False),
        sa.Column("unwound", sa.Integer(), nullable=False),
        sa.Column("funding_collected", DecimalType()),
        sa.Column("fees_paid", DecimalType()),
        sa.Column("realized_net_pnl", DecimalType()),
        sa.Column("starting_equity", DecimalType()),
        sa.Column("ending_equity", DecimalType()),
        sa.Column("error", sa.String(512)),
        sa.Column("params", json_type()),
        sa.Column("result", json_type()),
    )
    op.create_index("ix_carry_runs_bot_instance_id", "carry_runs", ["bot_instance_id"])
    op.create_index("ix_carry_runs_run_id", "carry_runs", ["run_id"])
    op.create_index("ix_carry_runs_status", "carry_runs", ["status"])
    op.create_index("ix_carry_runs_symbol", "carry_runs", ["symbol"])


def downgrade() -> None:
    op.drop_table("carry_runs")
