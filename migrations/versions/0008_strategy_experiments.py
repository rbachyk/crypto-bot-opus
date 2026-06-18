"""strategy experiments (dashboard-triggered multi-symbol combined backtests)

Revision ID: 0008_strategy_experiments
Revises: 0007_carry_runs
Create Date: 2026-06-18

Adds ``strategy_experiments`` — one strategy (family member) + config run across a basket of
symbols on the multi-symbol combined base; headline combined metrics for comparison + the full
result JSON, surfaced read-only on the dashboard.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, UTCDateTime, json_type

revision: str = "0008_strategy_experiments"
down_revision: str | None = "0007_carry_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_experiments",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("family", sa.String(24), nullable=False),
        sa.Column("config_version", sa.String(32)),
        sa.Column("symbols", json_type()),
        sa.Column("timeframe", sa.String(8), nullable=False),
        sa.Column("window_start", UTCDateTime()),
        sa.Column("window_end", UTCDateTime()),
        sa.Column("started_at", UTCDateTime()),
        sa.Column("finished_at", UTCDateTime()),
        sa.Column("starting_equity", DecimalType()),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        sa.Column("net_profit", DecimalType()),
        sa.Column("profit_factor", DecimalType()),
        sa.Column("expectancy_r", DecimalType()),
        sa.Column("win_rate", DecimalType()),
        sa.Column("max_drawdown_pct", DecimalType()),
        sa.Column("error", sa.String(512)),
        sa.Column("config", json_type()),
        sa.Column("result", json_type()),
    )
    op.create_index(
        "ix_strategy_experiments_bot_instance_id", "strategy_experiments", ["bot_instance_id"]
    )
    op.create_index("ix_strategy_experiments_run_id", "strategy_experiments", ["run_id"])
    op.create_index("ix_strategy_experiments_status", "strategy_experiments", ["status"])
    op.create_index(
        "ix_strategy_experiments_strategy_name", "strategy_experiments", ["strategy_name"]
    )
    op.create_index("ix_strategy_experiments_family", "strategy_experiments", ["family"])


def downgrade() -> None:
    op.drop_table("strategy_experiments")
