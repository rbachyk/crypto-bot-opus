"""Strategy experiments: executor (multi-symbol combined backtest) + background-job route."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.dashboard.experiment_jobs import (
    ExperimentScheduler,
    ExperimentSpec,
    execute_strategy_experiment,
)
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.models import StrategyExperiment
from crypto_trading_bot.db.repositories import StrategyExperimentRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from tests.conftest import alembic_config, make_settings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
AUTH = ("admin", "secret")


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'exp.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def _klines(symbol: str, n: int) -> list[Kline]:
    """A gently trending series with small wicks (enough bars to warm up any strategy)."""
    out: list[Kline] = []
    for i in range(n):
        c = D("100") + D("0.1") * D(i)
        out.append(
            Kline(
                exchange=Exchange.bybit,
                symbol=symbol,
                timeframe=Timeframe.h1,
                open_time=_T0 + timedelta(hours=i),
                close_time=_T0 + timedelta(hours=i + 1),
                open=c,
                high=c * D("1.004"),
                low=c * D("0.996"),
                close=c,
                volume=D("100"),
            )
        )
    return out


def _fetch(n: int = 120):
    def fetch(symbols, timeframe, start, end):
        return {s: _klines(s, n) for s in symbols}

    return fetch


def _queue(db: Database, instance: str, *, strategy: str, symbols: list[str]) -> str:
    run_id = new_id()
    with db.session() as session:
        session.add(
            StrategyExperiment(
                bot_instance_id=instance,
                run_id=run_id,
                status="queued",
                strategy_name=strategy,
                family="trend",
                timeframe="1h",
                symbols=symbols,
                config={},
            )
        )
    return run_id


# --- executor ----------------------------------------------------------------


def test_experiment_completes_with_combined_metrics(fresh_db: Database) -> None:
    settings = make_settings()
    symbols = ["BTCUSDT", "ETHUSDT"]
    run_id = _queue(
        fresh_db, settings.bot_instance_id, strategy="ma_trend_pullback", symbols=symbols
    )
    execute_strategy_experiment(
        fresh_db,
        settings,
        run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=symbols),
        fetch=_fetch(),
    )
    with fresh_db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(
            run_id, bot_instance_id=settings.bot_instance_id
        )
        assert exp is not None
        assert exp.status == "completed"
        assert exp.config_version  # recorded
        assert exp.result is not None and "combined" in exp.result and "per_symbol" in exp.result
        assert exp.trade_count >= 0  # combined trade count across the basket


def test_experiment_fails_on_no_data(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = _queue(
        fresh_db, settings.bot_instance_id, strategy="ma_trend_pullback", symbols=["BTCUSDT"]
    )

    def empty_fetch(symbols, timeframe, start, end):
        return {s: [] for s in symbols}

    execute_strategy_experiment(
        fresh_db,
        settings,
        run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
        fetch=empty_fetch,
    )
    with fresh_db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(
            run_id, bot_instance_id=settings.bot_instance_id
        )
        assert exp is not None and exp.status == "failed"
        assert exp.error and "no usable" in exp.error


# --- route (background job, inline scheduler) --------------------------------


def _client(fresh_db: Database) -> TestClient:
    settings = make_settings(dashboard_auth_password="secret")
    scheduler = ExperimentScheduler(fetch=_fetch(), inline=True)  # synchronous for tests
    app = create_app(settings, database=fresh_db, experiment_scheduler=scheduler)
    return TestClient(app)


def test_experiment_route_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).get("/experiments").status_code == 401
    assert _client(fresh_db).post("/experiments/run?strategy=ma_trend_pullback").status_code == 401


def test_experiment_route_rejects_unknown_strategy(fresh_db: Database) -> None:
    r = _client(fresh_db).post("/experiments/run?strategy=nope", auth=AUTH)
    assert r.status_code == 400


def test_experiment_route_launches_and_compares(fresh_db: Database) -> None:
    client = _client(fresh_db)
    resp = client.post(
        "/experiments/run?strategy=ma_trend_pullback&symbols=BTCUSDT,ETHUSDT", auth=AUTH
    )
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]
    body = client.get("/experiments", auth=AUTH).json()
    row = next(r for r in body["experiments"] if r["run_id"] == run_id)
    assert row["status"] == "completed"
    assert row["strategy_name"] == "ma_trend_pullback"
    assert row["family"] == "trend"
    assert row["symbols"] == ["BTCUSDT", "ETHUSDT"]


def test_strategy_families_route(fresh_db: Database) -> None:
    body = _client(fresh_db).get("/strategies/families", auth=AUTH).json()
    names = {s["name"] for s in body["strategies"]}
    assert {"ma_trend_pullback", "vol_expansion_breakout", "range_mean_reversion_vwap"} <= names
