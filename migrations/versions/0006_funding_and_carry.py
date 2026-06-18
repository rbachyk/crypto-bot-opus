"""funding rates + carry reports (funding/basis carry research persistence)

Revision ID: 0006_funding_and_carry
Revises: 0005_gate_a_reports
Create Date: 2026-06-18

Adds two tables for the funding/basis carry direction:

* ``funding_rates`` — public perpetual funding settlements (reference data, upserted by the
  natural key ``(exchange, symbol, funding_time)``), mirroring ``market_klines``.
* ``carry_reports`` — stored funding/basis carry analyzer results (slice 1/3), surfaced
  read-only on the dashboard. Research evidence only — never a trading authorization.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, UTCDateTime, json_type

# revision identifiers, used by Alembic.
revision: str = "0006_funding_and_carry"
down_revision: str | None = "0005_gate_a_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "funding_rates",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("funding_time", UTCDateTime(), nullable=False),
        sa.Column("rate", DecimalType(), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=False),
        sa.Column("source", json_type()),
        sa.UniqueConstraint(
            "exchange", "symbol", "funding_time", name="uq_funding_rates_natural_key"
        ),
    )
    op.create_index("ix_funding_rates_bot_instance_id", "funding_rates", ["bot_instance_id"])
    op.create_index(
        "ix_funding_rates_series", "funding_rates", ["exchange", "symbol", "funding_time"]
    )

    op.create_table(
        "carry_reports",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("report_type", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("window_start", UTCDateTime()),
        sa.Column("window_end", UTCDateTime()),
        sa.Column("n_settlements", sa.Integer(), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=False),
        sa.Column("years", DecimalType()),
        sa.Column("net_annualized", DecimalType()),
        sa.Column("net_annualized_stress", DecimalType()),
        sa.Column("edge_positive", sa.Boolean(), nullable=False),
        sa.Column("edge_positive_stress", sa.Boolean()),
        sa.Column("report", json_type()),
    )
    op.create_index("ix_carry_reports_bot_instance_id", "carry_reports", ["bot_instance_id"])
    op.create_index("ix_carry_reports_run_id", "carry_reports", ["run_id"])
    op.create_index("ix_carry_reports_report_type", "carry_reports", ["report_type"])
    op.create_index("ix_carry_reports_symbol", "carry_reports", ["symbol"])


def downgrade() -> None:
    op.drop_table("carry_reports")
    op.drop_table("funding_rates")
