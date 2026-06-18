"""out-of-sample validation columns on strategy_experiments

Revision ID: 0009_experiment_oos
Revises: 0008_strategy_experiments
Create Date: 2026-06-18

Adds the combined out-of-sample (Gate A) result to ``strategy_experiments`` — the validation
verdict is applied to the multi-symbol *combined* OOS metrics, not a single symbol.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType

revision: str = "0009_experiment_oos"
down_revision: str | None = "0008_strategy_experiments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = [
    ("oos_passed", sa.Boolean()),
    ("oos_trade_count", sa.Integer()),
    ("oos_net_profit", DecimalType()),
    ("oos_expectancy_r", DecimalType()),
    ("oos_profit_factor", DecimalType()),
    ("oos_max_drawdown_pct", DecimalType()),
]


def upgrade() -> None:
    for name, col_type in _COLUMNS:
        op.add_column("strategy_experiments", sa.Column(name, col_type))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("strategy_experiments", name)
