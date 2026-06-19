"""End-to-end: klines → strategy → risk → execution → persistence → dashboard read-back.

The unit/integration tests each cover one stage; this exercises the **whole seam as one flow** on
a single database: ingest market data, run a paper trading session (which routes signal → risk →
simulated broker → recorder), then read everything back through the authenticated dashboard API.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.data.repository import MarketKlineRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.execution.session import run_trading_session
from tests.conftest import alembic_config, make_settings
from tests.execution.helpers import OneShotStrategy, long_signal, winning_long_candles

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

AUTH = ("admin", "secret")


@pytest.fixture()
def db_url(tmp_path: Path) -> Iterator[str]:
    url = f"sqlite:///{tmp_path / 'e2e.db'}"
    command.upgrade(alembic_config(url), "head")
    yield url


def test_full_pipeline_data_to_dashboard(db_url: str) -> None:
    settings = make_settings(database_url=db_url, dashboard_auth_password="secret")
    inst = settings.bot_instance_id
    candles = winning_long_candles()

    # 1) Ingest the market data (the data layer the dashboard reads for freshness + regime).
    db = Database(db_url)
    with db.session() as session:
        MarketKlineRepository(session).upsert_many(list(candles), bot_instance_id=inst)

    # 2) Run a paper session: strategy → risk → simulated execution → recorder (own DB, same file).
    result = run_trading_session(
        mode=RunMode.paper, candles=candles, settings=settings,
        strategy=OneShotStrategy(1, long_signal()),
    )
    assert result.trades_closed == 1

    # 3) Read the whole thing back through the authenticated dashboard.
    client = TestClient(create_app(settings, database=db))

    status = client.get("/status", auth=AUTH).json()
    assert status["realized_pnl"] == str(result.net_pnl)  # P&L flows through to the header
    assert status["last_data_timestamp"] is not None  # ingested klines surface as "last data"
    assert status["regime_snapshot"] is not None  # regime classified from the ingested klines

    sessions = client.get("/sessions", auth=AUTH).json()["sessions"]
    assert len(sessions) == 1
    run = sessions[0]
    assert run["trading_mode"] == "paper" and run["status"] == "closed"
    assert run["trade_count"] == 1 and run["net_profit"] == str(result.net_pnl)

    trades = client.get("/trades", auth=AUTH).json()
    assert len(trades) == 1
    assert trades[0]["trading_mode"] == "paper"
    assert trades[0]["session_id"] == run["session_id"]  # trade tagged to the run

    perf = client.get("/performance/summary", auth=AUTH).json()
    assert perf["trade_count"] == 1 and perf["net_profit"] == str(result.net_pnl)

    decisions = client.get("/decisions", auth=AUTH).json()
    assert any(d["action"] == "enter" for d in decisions)  # the entry decision is recorded

    db.dispose()


def test_scoping_isolates_the_run_end_to_end(db_url: str) -> None:
    # The run picker's scope filter holds across the real pipeline, not just seeded rows.
    settings = make_settings(database_url=db_url, dashboard_auth_password="secret")
    run_trading_session(
        mode=RunMode.paper, candles=winning_long_candles(), settings=settings,
        strategy=OneShotStrategy(1, long_signal()),
    )
    db = Database(db_url)
    client = TestClient(create_app(settings, database=db))
    sid = client.get("/sessions", auth=AUTH).json()["sessions"][0]["session_id"]

    scoped = client.get(f"/performance/summary?session_id={sid}", auth=AUTH).json()
    other = client.get("/performance/summary?session_id=does-not-exist", auth=AUTH).json()
    assert scoped["trade_count"] == 1
    assert other["trade_count"] == 0  # a different run sees none of this run's trades
    db.dispose()
