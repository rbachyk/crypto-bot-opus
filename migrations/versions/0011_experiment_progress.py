"""live progress fraction on strategy_experiments

Revision ID: 0011_experiment_progress
Revises: 0010_experiment_variant
Create Date: 2026-06-19

Adds ``progress`` (0..1) to ``strategy_experiments`` so a running backtest can report how far it
is, driving the per-run + overall progress bar on the dashboard.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_experiment_progress"
down_revision: str | None = "0010_experiment_variant"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategy_experiments", sa.Column("progress", sa.Float()))


def downgrade() -> None:
    op.drop_column("strategy_experiments", "progress")
