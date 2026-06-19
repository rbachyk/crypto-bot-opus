"""Tests proving the Alembic migrations run (upgrade and downgrade)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from sqlalchemy import create_engine, inspect

from tests.conftest import alembic_config

EXPECTED_TABLES = {
    "orders",
    "fills",
    "positions",
    "closed_trades",
    "strategy_signals",
    "strategy_decisions",
    "risk_decisions",
    "account_snapshots",
    "performance_snapshots",
    "audit_events",
    "config_snapshots",
}


def _sqlite_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'migrate.db'}"


def test_upgrade_creates_all_tables(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path)
    command.upgrade(alembic_config(url), "head")

    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert EXPECTED_TABLES.issubset(tables)
    assert "alembic_version" in tables


def test_decimal_columns_are_lossless_text_on_sqlite(tmp_path: Path) -> None:
    # On SQLite the Decimal columns must be text (not NUMERIC) to avoid float coercion.
    url = _sqlite_url(tmp_path)
    command.upgrade(alembic_config(url), "head")

    engine = create_engine(url)
    try:
        cols = {c["name"]: c["type"] for c in inspect(engine).get_columns("orders")}
    finally:
        engine.dispose()

    assert "VARCHAR" in str(cols["quantity"]).upper()


def test_experiment_variant_column_present(tmp_path: Path) -> None:
    # 0010 adds the `variant` tag used by the screen-then-combine selector.
    url = _sqlite_url(tmp_path)
    command.upgrade(alembic_config(url), "head")

    engine = create_engine(url)
    try:
        cols = {c["name"] for c in inspect(engine).get_columns("strategy_experiments")}
        indexes = {i["name"] for i in inspect(engine).get_indexes("strategy_experiments")}
    finally:
        engine.dispose()

    assert "variant" in cols
    assert "ix_strategy_experiments_variant" in indexes
    assert "progress" in cols  # 0011: live per-run progress fraction


def test_trading_sessions_table_and_session_tags(tmp_path: Path) -> None:
    # 0012: the trading_sessions table + session_id on every operational record.
    url = _sqlite_url(tmp_path)
    command.upgrade(alembic_config(url), "head")

    engine = create_engine(url)
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        trade_cols = {c["name"] for c in insp.get_columns("closed_trades")}
        order_cols = {c["name"] for c in insp.get_columns("orders")}
    finally:
        engine.dispose()

    assert "trading_sessions" in tables
    assert "session_id" in trade_cols
    assert "session_id" in order_cols


def test_experiments_paused_column_present(tmp_path: Path) -> None:
    # 0013: durable experiment-worker pause flag.
    url = _sqlite_url(tmp_path)
    command.upgrade(alembic_config(url), "head")
    engine = create_engine(url)
    try:
        cols = {c["name"] for c in inspect(engine).get_columns("bot_control_state")}
    finally:
        engine.dispose()
    assert "experiments_paused" in cols


def test_downgrade_drops_all_tables(tmp_path: Path) -> None:
    url = _sqlite_url(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")

    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert EXPECTED_TABLES.isdisjoint(tables)
