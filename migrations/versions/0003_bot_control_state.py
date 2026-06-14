"""bot control state (dashboard operational controls)

Revision ID: 0003_bot_control_state
Revises: 0002_market_klines
Create Date: 2026-06-14

Adds the ``bot_control_state`` table (one row per instance) holding pause /
emergency-stop flags that the Phase 7 dashboard mutates.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import UTCDateTime

# revision identifiers, used by Alembic.
revision: str = "0003_bot_control_state"
down_revision: str | None = "0002_market_klines"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bot_control_state",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("new_entries_paused", sa.Boolean(), nullable=False),
        sa.Column("emergency_stop_active", sa.Boolean(), nullable=False),
        sa.Column("flatten_requested_at", UTCDateTime()),
        sa.Column("updated_at", UTCDateTime()),
        sa.UniqueConstraint("bot_instance_id", name="uq_bot_control_state_instance"),
    )
    op.create_index(
        "ix_bot_control_state_bot_instance_id", "bot_control_state", ["bot_instance_id"]
    )


def downgrade() -> None:
    op.drop_table("bot_control_state")
