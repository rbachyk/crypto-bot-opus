"""experiments_paused flag on bot_control_state

Revision ID: 0013_experiments_paused
Revises: 0012_trading_sessions
Create Date: 2026-06-19

Durable pause flag for the experiment worker — survives restarts so a paused queue stays paused
across a redeploy and resumes from where it left off.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_experiments_paused"
down_revision: str | None = "0012_trading_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "bot_control_state",
        sa.Column(
            "experiments_paused", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )


def downgrade() -> None:
    op.drop_column("bot_control_state", "experiments_paused")
