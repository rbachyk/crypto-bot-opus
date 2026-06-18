"""Dashboard-triggered carry runs: executor, repository, and the background-job route."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.dashboard.carry_jobs import (
    CarryRunParams,
    CarryRunScheduler,
    execute_carry_run,
)
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.models import CarryRun
from crypto_trading_bot.db.repositories import CarryRunRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, FundingRate, Kline, Timeframe
from tests.conftest import alembic_config, make_settings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
AUTH = ("admin", "secret")


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def _aligned(n: int, rate: str) -> tuple[list[FundingRate], list[Kline], list[Kline]]:
    """n funding settlements (8h apart) + perp & spot 1h klines aligned to each settlement."""
    rates, perp, spot = [], [], []
    for i in range(n):
        t = _T0 + timedelta(hours=8 * i)
        rates.append(
            FundingRate(exchange=Exchange.bybit, symbol="ETHUSDT", funding_time=t, rate=D(rate))
        )
        for book, price in ((perp, "100"), (spot, "100")):
            book.append(
                Kline(
                    exchange=Exchange.bybit,
                    symbol="ETHUSDT",
                    timeframe=Timeframe.h1,
                    open_time=t,
                    close_time=t + timedelta(hours=1),
                    open=D(price),
                    high=D(price),
                    low=D(price),
                    close=D(price),
                    volume=D("1"),
                )
            )
    return rates, perp, spot


def _fake_fetch(n: int, rate: str):
    def fetch(symbol, start, end):
        return _aligned(n, rate)

    return fetch


def _queue_run(db: Database, instance: str, symbol: str = "ETHUSDT") -> str:
    run_id = new_id()
    with db.session() as session:
        session.add(
            CarryRun(
                bot_instance_id=instance,
                run_id=run_id,
                status="queued",
                mode="paper",
                symbol=symbol,
            )
        )
    return run_id


# --- executor ----------------------------------------------------------------


def test_executor_completes_and_records_metrics(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = _queue_run(fresh_db, settings.bot_instance_id)
    # Strong, sustained funding → the strategy opens at least once.
    execute_carry_run(
        fresh_db, settings, run_id=run_id, params=CarryRunParams(), fetch=_fake_fetch(120, "0.0002")
    )
    with fresh_db.session() as session:
        run = CarryRunRepository(session).by_run_id(
            run_id, bot_instance_id=settings.bot_instance_id
        )
        assert run is not None
        assert run.status == "completed"
        assert run.events == 120
        assert run.opened >= 1
        assert run.funding_collected is not None
        assert run.finished_at is not None
        assert run.result is not None


def test_executor_records_failure_on_insufficient_data(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = _queue_run(fresh_db, settings.bot_instance_id)
    execute_carry_run(
        fresh_db, settings, run_id=run_id, params=CarryRunParams(), fetch=_fake_fetch(1, "0.0002")
    )
    with fresh_db.session() as session:
        run = CarryRunRepository(session).by_run_id(
            run_id, bot_instance_id=settings.bot_instance_id
        )
        assert run is not None
        assert run.status == "failed"
        assert run.error and "insufficient" in run.error


def test_repository_recent_and_by_run_id(fresh_db: Database) -> None:
    settings = make_settings()
    rid = _queue_run(fresh_db, settings.bot_instance_id)
    with fresh_db.session() as session:
        repo = CarryRunRepository(session)
        assert repo.by_run_id(rid, bot_instance_id=settings.bot_instance_id) is not None
        assert len(repo.recent(bot_instance_id=settings.bot_instance_id)) == 1


# --- route (background job, inline scheduler) --------------------------------


def _client(fresh_db: Database, *, n: int = 120, rate: str = "0.0002") -> TestClient:
    settings = make_settings(dashboard_auth_password="secret")
    scheduler = CarryRunScheduler(fetch=_fake_fetch(n, rate), inline=True)  # synchronous for tests
    app = create_app(settings, database=fresh_db, carry_run_scheduler=scheduler)
    return TestClient(app)


def test_carry_run_route_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/carry/run").status_code == 401
    assert _client(fresh_db).get("/carry/runs").status_code == 401


def test_carry_run_route_launches_and_completes(fresh_db: Database) -> None:
    client = _client(fresh_db)
    resp = client.post("/carry/run?symbol=ETHUSDT", auth=AUTH)
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]
    # Inline scheduler ran it synchronously → it should already be completed.
    runs = client.get("/carry/runs", auth=AUTH).json()
    row = next(r for r in runs if r["run_id"] == run_id)
    assert row["status"] == "completed"
    assert row["opened"] >= 1
    assert row["symbol"] == "ETHUSDT"
