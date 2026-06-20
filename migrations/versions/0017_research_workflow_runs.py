"""research workflow runs (dashboard-controlled research orchestration)

Revision ID: 0017_research_workflow_runs
Revises: 0016_candidate_selected_flag
Create Date: 2026-06-20

Adds ``research_workflow_runs`` - one row per dashboard-controlled research workflow run. The full
dependency-locked step/artifact/gate state lives in the ``state`` JSON column; scalar columns are
for listing. Research-only; no orders are placed from a workflow run (P2B).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import UTCDateTime, json_type

revision: str = "0017_research_workflow_runs"
down_revision: str | None = "0016_candidate_selected_flag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_workflow_runs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("current_step", sa.String(32)),
        sa.Column("input_data_path", sa.String(512)),
        sa.Column("updated_at", UTCDateTime()),
        sa.Column("state", json_type(), nullable=False),
    )
    op.create_index(
        "ix_research_workflow_runs_bot_instance_id", "research_workflow_runs", ["bot_instance_id"]
    )
    op.create_index("ix_research_workflow_runs_run_id", "research_workflow_runs", ["run_id"])


def downgrade() -> None:
    op.drop_table("research_workflow_runs")
