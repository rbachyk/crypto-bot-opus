"""initial operational records

Revision ID: 0001_initial
Revises:
Create Date: 2026-06-13

Creates the Phase 2 persistence schema. Money/price/quantity/fee/P&L/risk columns
use ``DecimalType`` (NUMERIC on PostgreSQL, text on SQLite) to preserve Decimal
precision exactly on either backend. Every table carries ``bot_instance_id``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from crypto_trading_bot.db.types import DecimalType, json_type

# revision identifiers, used by Alembic.
revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column]:
    """The three columns shared by every operational record."""
    return [
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bot_instance_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def _instance_index(table: str) -> None:
    op.create_index(f"ix_{table}_bot_instance_id", table, ["bot_instance_id"])


def upgrade() -> None:
    # --- orders ------------------------------------------------------------
    op.create_table(
        "orders",
        *_base_columns(),
        sa.Column("client_order_id", sa.String(64), nullable=False),
        sa.Column("exchange_order_id", sa.String(64)),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("order_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("price", DecimalType()),
        sa.Column("stop_price", DecimalType()),
        sa.Column("quantity", DecimalType(), nullable=False),
        sa.Column("filled_quantity", DecimalType(), nullable=False),
        sa.Column("strategy_name", sa.String(64)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    _instance_index("orders")
    op.create_index("ix_orders_client_order_id", "orders", ["client_order_id"])
    op.create_index("ix_orders_symbol", "orders", ["symbol"])
    op.create_index("ix_orders_instance_symbol", "orders", ["bot_instance_id", "symbol"])

    # --- fills -------------------------------------------------------------
    op.create_table(
        "fills",
        *_base_columns(),
        sa.Column(
            "order_id",
            sa.String(32),
            sa.ForeignKey("orders.id", name="fk_fills_order_id_orders"),
        ),
        sa.Column("exec_id", sa.String(64)),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("price", DecimalType(), nullable=False),
        sa.Column("quantity", DecimalType(), nullable=False),
        sa.Column("fee", DecimalType(), nullable=False),
        sa.Column("fee_currency", sa.String(16)),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("filled_at", sa.DateTime(timezone=True)),
    )
    _instance_index("fills")
    op.create_index("ix_fills_order_id", "fills", ["order_id"])
    op.create_index("ix_fills_symbol", "fills", ["symbol"])

    # --- positions ---------------------------------------------------------
    op.create_table(
        "positions",
        *_base_columns(),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("quantity", DecimalType(), nullable=False),
        sa.Column("entry_price", DecimalType(), nullable=False),
        sa.Column("leverage", DecimalType(), nullable=False),
        sa.Column("liquidation_price", DecimalType()),
        sa.Column("unrealized_pnl", DecimalType(), nullable=False),
        sa.Column("realized_pnl", DecimalType(), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    _instance_index("positions")
    op.create_index("ix_positions_symbol", "positions", ["symbol"])

    # --- closed_trades -----------------------------------------------------
    op.create_table(
        "closed_trades",
        *_base_columns(),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("strategy_name", sa.String(64)),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("quantity", DecimalType(), nullable=False),
        sa.Column("entry_price", DecimalType(), nullable=False),
        sa.Column("exit_price", DecimalType(), nullable=False),
        sa.Column("gross_pnl", DecimalType(), nullable=False),
        sa.Column("fees", DecimalType(), nullable=False),
        sa.Column("funding", DecimalType(), nullable=False),
        sa.Column("net_pnl", DecimalType(), nullable=False),
        sa.Column("initial_risk", DecimalType()),
        sa.Column("r_multiple", DecimalType()),
        sa.Column("planned_rr", DecimalType()),
        sa.Column("realized_rr", DecimalType()),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
    )
    _instance_index("closed_trades")
    op.create_index("ix_closed_trades_symbol", "closed_trades", ["symbol"])
    op.create_index("ix_closed_trades_strategy_name", "closed_trades", ["strategy_name"])
    op.create_index("ix_closed_trades_trading_mode", "closed_trades", ["trading_mode"])
    op.create_index(
        "ix_closed_trades_instance_symbol", "closed_trades", ["bot_instance_id", "symbol"]
    )

    # --- strategy_signals --------------------------------------------------
    op.create_table(
        "strategy_signals",
        *_base_columns(),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("timeframe", sa.String(8)),
        sa.Column("signal_type", sa.String(16), nullable=False),
        sa.Column("strength", DecimalType()),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("payload", json_type()),
    )
    _instance_index("strategy_signals")
    op.create_index("ix_strategy_signals_symbol", "strategy_signals", ["symbol"])
    op.create_index("ix_strategy_signals_strategy_name", "strategy_signals", ["strategy_name"])

    # --- strategy_decisions ------------------------------------------------
    op.create_table(
        "strategy_decisions",
        *_base_columns(),
        sa.Column(
            "signal_id",
            sa.String(32),
            sa.ForeignKey(
                "strategy_signals.id",
                name="fk_strategy_decisions_signal_id_strategy_signals",
            ),
        ),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("side", sa.String(8)),
        sa.Column("proposed_entry", DecimalType()),
        sa.Column("proposed_stop", DecimalType()),
        sa.Column("proposed_target", DecimalType()),
        sa.Column("rationale", sa.String(512)),
        sa.Column("trading_mode", sa.String(16), nullable=False),
    )
    _instance_index("strategy_decisions")
    op.create_index("ix_strategy_decisions_signal_id", "strategy_decisions", ["signal_id"])
    op.create_index("ix_strategy_decisions_symbol", "strategy_decisions", ["symbol"])
    op.create_index("ix_strategy_decisions_strategy_name", "strategy_decisions", ["strategy_name"])

    # --- risk_decisions ----------------------------------------------------
    op.create_table(
        "risk_decisions",
        *_base_columns(),
        sa.Column(
            "strategy_decision_id",
            sa.String(32),
            sa.ForeignKey(
                "strategy_decisions.id",
                name="fk_risk_decisions_strategy_decision_id_strategy_decisions",
            ),
        ),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("reject_reason", sa.String(48)),
        sa.Column("requested_risk", DecimalType()),
        sa.Column("approved_quantity", DecimalType()),
        sa.Column("stop_price", DecimalType()),
        sa.Column("account_equity", DecimalType()),
        sa.Column("trading_mode", sa.String(16), nullable=False),
    )
    _instance_index("risk_decisions")
    op.create_index(
        "ix_risk_decisions_strategy_decision_id", "risk_decisions", ["strategy_decision_id"]
    )
    op.create_index("ix_risk_decisions_symbol", "risk_decisions", ["symbol"])

    # --- account_snapshots -------------------------------------------------
    op.create_table(
        "account_snapshots",
        *_base_columns(),
        sa.Column("equity", DecimalType(), nullable=False),
        sa.Column("balance", DecimalType(), nullable=False),
        sa.Column("unrealized_pnl", DecimalType(), nullable=False),
        sa.Column("realized_pnl_today", DecimalType(), nullable=False),
        sa.Column("open_positions", sa.Integer(), nullable=False),
        sa.Column("trading_mode", sa.String(16), nullable=False),
    )
    _instance_index("account_snapshots")

    # --- performance_snapshots ---------------------------------------------
    op.create_table(
        "performance_snapshots",
        *_base_columns(),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True)),
        sa.Column("period_end", sa.DateTime(timezone=True)),
        sa.Column("net_profit", DecimalType(), nullable=False),
        sa.Column("gross_profit", DecimalType(), nullable=False),
        sa.Column("gross_loss", DecimalType(), nullable=False),
        sa.Column("total_fees", DecimalType(), nullable=False),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        sa.Column("win_rate", DecimalType()),
        sa.Column("expectancy", DecimalType()),
        sa.Column("expectancy_r", DecimalType()),
        sa.Column("profit_factor", DecimalType()),
        sa.Column("max_drawdown", DecimalType()),
        sa.Column("max_drawdown_pct", DecimalType()),
    )
    _instance_index("performance_snapshots")
    op.create_index(
        "ix_performance_snapshots_trading_mode", "performance_snapshots", ["trading_mode"]
    )

    # --- audit_events ------------------------------------------------------
    op.create_table(
        "audit_events",
        *_base_columns(),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("message", sa.String(1024), nullable=False),
        sa.Column("trading_mode", sa.String(16)),
        sa.Column("context", json_type()),
    )
    _instance_index("audit_events")
    op.create_index("ix_audit_events_event_type", "audit_events", ["event_type"])

    # --- config_snapshots --------------------------------------------------
    op.create_table(
        "config_snapshots",
        *_base_columns(),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("trading_mode", sa.String(16), nullable=False),
        sa.Column("config", json_type(), nullable=False),
    )
    _instance_index("config_snapshots")


def downgrade() -> None:
    for table in (
        "config_snapshots",
        "audit_events",
        "performance_snapshots",
        "account_snapshots",
        "risk_decisions",
        "strategy_decisions",
        "strategy_signals",
        "closed_trades",
        "positions",
        "fills",
        "orders",
    ):
        op.drop_table(table)
