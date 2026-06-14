"""market regime columns (Phase 11)

Revision ID: 0004_regime_columns
Revises: 0003_bot_control_state
Create Date: 2026-06-14

Adds a nullable ``regime`` column (plus index) to ``strategy_signals``,
``strategy_decisions``, and ``closed_trades`` so the rule-based regime detector's
classification can be recorded alongside signals/decisions/trades and used for
performance breakdown by regime. Nullable so legacy rows and no-detector runs are
unaffected.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_regime_columns"
down_revision: str | None = "0003_bot_control_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("strategy_signals", "strategy_decisions", "closed_trades")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("regime", sa.String(32), nullable=True))
        op.create_index(f"ix_{table}_regime", table, ["regime"])


def downgrade() -> None:
    for table in _TABLES:
        op.drop_index(f"ix_{table}_regime", table_name=table)
        op.drop_column(table, "regime")
