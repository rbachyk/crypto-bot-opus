"""Trading-session isolation: the run picker + scoped analytics (no data lake)."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.models import ClosedTrade, TradingSession
from crypto_trading_bot.db.session import Database
from tests.conftest import alembic_config, make_settings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

D = Decimal
AUTH = ("admin", "secret")
_T0 = datetime(2026, 6, 1, tzinfo=UTC)


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'sess.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def _session(db: Database, inst: str, *, mode: str, label: str) -> str:
    sid = new_id()
    with db.session() as s:
        s.add(
            TradingSession(
                bot_instance_id=inst,
                session_id=sid,
                trading_mode=mode,
                status="closed",
                strategy_name="regime_trend_continuation",
                symbols=["ETHUSDT"],
                starting_equity=D("100"),
                started_at=_T0,
            )
        )
    return sid


def _trade(db: Database, inst: str, *, sid: str | None, mode: str, net: str, i: int) -> None:
    with db.session() as s:
        s.add(
            ClosedTrade(
                bot_instance_id=inst,
                session_id=sid,
                symbol="ETHUSDT",
                side="long",
                strategy_name="regime_trend_continuation",
                trading_mode=mode,
                quantity=D("0.1"),
                entry_price=D("3000"),
                exit_price=D("3010"),
                gross_pnl=D(net),
                net_pnl=D(net),
                closed_at=_T0 + timedelta(hours=i),
            )
        )


def _client(db: Database) -> TestClient:
    settings = make_settings(dashboard_auth_password="secret")
    return TestClient(create_app(settings, database=db))


def test_sessions_route_lists_runs_with_summaries(fresh_db: Database) -> None:
    inst = make_settings().bot_instance_id
    a = _session(fresh_db, inst, mode="paper", label="A")
    b = _session(fresh_db, inst, mode="demo", label="B")
    _trade(fresh_db, inst, sid=a, mode="paper", net="10", i=1)
    _trade(fresh_db, inst, sid=a, mode="paper", net="-4", i=2)
    _trade(fresh_db, inst, sid=b, mode="demo", net="7", i=3)

    body = _client(fresh_db).get("/sessions", auth=AUTH).json()
    rows = {r["session_id"]: r for r in body["sessions"]}
    assert rows[a]["trade_count"] == 2 and rows[a]["net_profit"] == "6"
    assert rows[b]["trade_count"] == 1 and rows[b]["net_profit"] == "7"
    assert set(body["modes"]) == {"paper", "demo"}


def test_scope_isolates_a_single_run(fresh_db: Database) -> None:
    inst = make_settings().bot_instance_id
    a = _session(fresh_db, inst, mode="paper", label="A")
    b = _session(fresh_db, inst, mode="demo", label="B")
    _trade(fresh_db, inst, sid=a, mode="paper", net="10", i=1)
    _trade(fresh_db, inst, sid=b, mode="demo", net="999", i=2)
    client = _client(fresh_db)

    # Unscoped = the lake (both runs).
    allp = client.get("/performance/summary", auth=AUTH).json()
    assert allp["trade_count"] == 2

    # Scoped to run A = only A's single trade; run B's 999 never bleeds in.
    scoped = client.get(f"/performance/summary?session_id={a}", auth=AUTH).json()
    assert scoped["trade_count"] == 1
    assert scoped["net_profit"] == "10"

    # Scoped by mode works too.
    demo = client.get("/performance/summary?mode=demo", auth=AUTH).json()
    assert demo["trade_count"] == 1 and demo["net_profit"] == "999"


def test_scope_filters_trade_list(fresh_db: Database) -> None:
    inst = make_settings().bot_instance_id
    a = _session(fresh_db, inst, mode="paper", label="A")
    b = _session(fresh_db, inst, mode="paper", label="B")
    _trade(fresh_db, inst, sid=a, mode="paper", net="1", i=1)
    _trade(fresh_db, inst, sid=b, mode="paper", net="2", i=2)
    client = _client(fresh_db)
    rows = client.get(f"/trades?session_id={a}", auth=AUTH).json()
    assert len(rows) == 1 and rows[0]["session_id"] == a


def test_unassigned_scope_selects_untagged_trades(fresh_db: Database) -> None:
    inst = make_settings().bot_instance_id
    a = _session(fresh_db, inst, mode="paper", label="A")
    _trade(fresh_db, inst, sid=a, mode="paper", net="5", i=1)
    _trade(fresh_db, inst, sid=None, mode="paper", net="3", i=2)  # legacy, no session
    body = _client(fresh_db).get("/sessions", auth=AUTH).json()
    assert body["untagged"] is not None and body["untagged"]["trade_count"] == 1

    scoped = _client(fresh_db).get("/performance/summary?session_id=__none__", auth=AUTH).json()
    assert scoped["trade_count"] == 1 and scoped["net_profit"] == "3"
