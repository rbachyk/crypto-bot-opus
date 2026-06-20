"""research workflow jobs (durable background step execution)

Revision ID: 0018_research_workflow_jobs
Revises: 0017_research_workflow_runs
Create Date: 2026-06-20

Adds ``research_workflow_jobs`` - one durable background job per workflow step run (P2C). Long
steps execute off the HTTP request through a worker; this row tracks status/progress/heartbeat/
cancel and stores the job's artifacts + gate results in ``state``. Research-only.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import UTCDateTime, json_type

revision: str = "0018_research_workflow_jobs"
down_revision: str | None = "0017_research_workflow_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_workflow_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("job_id", sa.String(32), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=False),
        sa.Column("step_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("progress_percent", sa.Integer(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("worker_id", sa.String(64)),
        sa.Column("heartbeat_at", UTCDateTime()),
        sa.Column("started_at", UTCDateTime()),
        sa.Column("finished_at", UTCDateTime()),
        sa.Column("error_message", sa.String(1024)),
        sa.Column("state", json_type(), nullable=False),
    )
    op.create_index(
        "ix_research_workflow_jobs_bot_instance_id", "research_workflow_jobs", ["bot_instance_id"]
    )
    op.create_index("ix_research_workflow_jobs_job_id", "research_workflow_jobs", ["job_id"])
    op.create_index("ix_research_workflow_jobs_run_id", "research_workflow_jobs", ["run_id"])
    op.create_index("ix_research_workflow_jobs_status", "research_workflow_jobs", ["status"])


def downgrade() -> None:
    op.drop_table("research_workflow_jobs")
