"""gate A reports (stored backtest→paper validation evidence)

Revision ID: 0005_gate_a_reports
Revises: 0004_regime_columns
Create Date: 2026-06-15

Adds the ``gate_a_reports`` table holding offline Gate A backtest results per strategy
(full-window + out-of-sample summary + pass/fail), surfaced read-only on the dashboard.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, UTCDateTime, json_type

# revision identifiers, used by Alembic.
revision: str = "0005_gate_a_reports"
down_revision: str | None = "0004_regime_columns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "gate_a_reports",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("timeframe", sa.String(8), nullable=False),
        sa.Column("window_start", UTCDateTime()),
        sa.Column("window_end", UTCDateTime()),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("strategy_version", sa.String(32)),
        sa.Column("config_version", sa.String(32)),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        sa.Column("net_profit", DecimalType(), nullable=False),
        sa.Column("expectancy_r", DecimalType()),
        sa.Column("profit_factor", DecimalType()),
        sa.Column("max_drawdown_pct", DecimalType()),
        sa.Column("oos_trade_count", sa.Integer(), nullable=False),
        sa.Column("oos_net_profit", DecimalType()),
        sa.Column("oos_expectancy_r", DecimalType()),
        sa.Column("oos_profit_factor", DecimalType()),
        sa.Column("oos_max_drawdown_pct", DecimalType()),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("report", json_type()),
    )
    op.create_index("ix_gate_a_reports_bot_instance_id", "gate_a_reports", ["bot_instance_id"])
    op.create_index("ix_gate_a_reports_run_id", "gate_a_reports", ["run_id"])
    op.create_index("ix_gate_a_reports_symbol", "gate_a_reports", ["symbol"])
    op.create_index("ix_gate_a_reports_strategy_name", "gate_a_reports", ["strategy_name"])


def downgrade() -> None:
    op.drop_table("gate_a_reports")
