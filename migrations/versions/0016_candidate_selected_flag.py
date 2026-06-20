"""selected_for_execution flag on candidate_events

Revision ID: 0016_candidate_selected_flag
Revises: 0015_candidate_events
Create Date: 2026-06-20

Adds ``candidate_events.selected_for_execution`` - an explicit boolean marking the candidate that
won its decision cycle and was submitted to portfolio risk (CLAUDE.md §11 / P1A). It complements
``selection_status`` so a query can distinguish executed candidates without string matching.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_candidate_selected_flag"
down_revision: str | None = "0015_candidate_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "candidate_events",
        sa.Column(
            "selected_for_execution", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    op.drop_column("candidate_events", "selected_for_execution")
