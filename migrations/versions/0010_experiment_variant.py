"""variant tag on strategy_experiments (for variant screens)

Revision ID: 0010_experiment_variant
Revises: 0009_experiment_oos
Create Date: 2026-06-19

Adds ``variant`` to ``strategy_experiments`` — set when an experiment is an individual variant
*screen* run, so its result maps back to the variant (feeding the screen-then-combine selector).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_experiment_variant"
down_revision: str | None = "0009_experiment_oos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategy_experiments", sa.Column("variant", sa.String(64)))
    op.create_index("ix_strategy_experiments_variant", "strategy_experiments", ["variant"])


def downgrade() -> None:
    op.drop_index("ix_strategy_experiments_variant", table_name="strategy_experiments")
    op.drop_column("strategy_experiments", "variant")
