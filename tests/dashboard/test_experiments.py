"""Strategy experiments: executor (multi-symbol combined backtest) + background-job route."""

from __future__ import annotations

import time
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
        assert exp.result is not None and "full" in exp.result and "out_of_sample" in exp.result
        assert "combined" in exp.result["full"] and "per_symbol" in exp.result["full"]
        assert exp.trade_count >= 0  # combined trade count across the basket


def test_completed_experiment_reports_full_progress(fresh_db: Database) -> None:
    settings = make_settings()
    symbols = ["BTCUSDT"]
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
        assert exp is not None and exp.status == "completed"
        assert exp.progress == 1.0  # surfaced to the per-run progress bar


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


def test_experiment_defaults_to_large_backtest_capital(fresh_db: Database) -> None:
    # Backtests size against realistic capital (not the $100 live-safety figure) so the exchange
    # minimum order size doesn't distort per-trade risk and strangle the run via the DD limit.
    client = _client(fresh_db)
    run_id = client.post("/experiments/run?strategy=ma_trend_pullback&symbols=BTCUSDT", auth=AUTH)
    row = next(
        r
        for r in client.get("/experiments", auth=AUTH).json()["experiments"]
        if r["run_id"] == run_id.json()["run_id"]
    )
    assert row["starting_equity"] == "100000"


def test_experiment_accepts_custom_starting_equity(fresh_db: Database) -> None:
    client = _client(fresh_db)
    run_id = client.post(
        "/experiments/run?strategy=ma_trend_pullback&symbols=BTCUSDT&starting_equity=250000",
        auth=AUTH,
    )
    row = next(
        r
        for r in client.get("/experiments", auth=AUTH).json()["experiments"]
        if r["run_id"] == run_id.json()["run_id"]
    )
    assert row["starting_equity"] == "250000"
    bad = client.post(
        "/experiments/run?strategy=ma_trend_pullback&symbols=BTCUSDT&starting_equity=-5", auth=AUTH
    )
    assert bad.status_code == 400


def test_strategy_families_route(fresh_db: Database) -> None:
    body = _client(fresh_db).get("/strategies/families", auth=AUTH).json()
    names = {s["name"] for s in body["strategies"]}
    assert {"ma_trend_pullback", "vol_expansion_breakout", "range_mean_reversion_vwap"} <= names


# --- config + sweep ----------------------------------------------------------


def test_experiment_run_with_config_override(fresh_db: Database) -> None:
    client = _client(fresh_db)
    resp = client.post(
        '/experiments/run?strategy=regime_trend_continuation&symbols=BTCUSDT&config={"target_rr":"2.5"}',
        auth=AUTH,
    )
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]
    body = client.get("/experiments", auth=AUTH).json()
    row = next(r for r in body["experiments"] if r["run_id"] == run_id)
    assert row["config"]["target_rr"] == "2.5"
    assert row["config"]["_detector"] == "base"  # detector recorded for provenance
    assert row["status"] == "completed"


def test_experiment_run_rejects_bad_config(fresh_db: Database) -> None:
    client = _client(fresh_db)
    bad_key = client.post(
        '/experiments/run?strategy=regime_trend_continuation&config={"not_a_param":"1"}', auth=AUTH
    )
    assert bad_key.status_code == 400
    bad_json = client.post("/experiments/run?strategy=ma_trend_pullback&config=notjson", auth=AUTH)
    assert bad_json.status_code == 400


@pytest.mark.slow
def test_experiment_sweep_fans_out(fresh_db: Database) -> None:
    client = _client(fresh_db)
    resp = client.post(
        "/experiments/sweep?strategy=ma_trend_pullback&symbols=BTCUSDT&param=reward_rr&values=1.5,2,3",
        auth=AUTH,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["run_ids"]) == 3
    runs = client.get("/experiments", auth=AUTH).json()["experiments"]
    swept = [r for r in runs if r["run_id"] in body["run_ids"]]
    assert len(swept) == 3
    # Each ran with its own config value → distinct config_versions.
    configs = sorted(r["config"]["reward_rr"] for r in swept)
    assert configs == ["1.5", "2", "3"]
    assert len({r["config_version"] for r in swept}) == 3


def test_sweep_requires_auth_and_validates(fresh_db: Database) -> None:
    client = _client(fresh_db)
    assert (
        client.post("/experiments/sweep?strategy=ma_trend_pullback&param=x&values=1").status_code
        == 401
    )
    assert (
        client.post("/experiments/sweep?strategy=nope&param=x&values=1", auth=AUTH).status_code
        == 400
    )


def test_combination_runs_as_experiment(fresh_db: Database) -> None:
    # The regime-routed cross-family combination runs through the same multi-symbol path.
    client = _client(fresh_db)
    resp = client.post(
        "/experiments/run?strategy=regime_router_default&symbols=BTCUSDT,ETHUSDT", auth=AUTH
    )
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]
    row = next(
        r
        for r in client.get("/experiments", auth=AUTH).json()["experiments"]
        if r["run_id"] == run_id
    )
    assert row["status"] == "completed"
    assert row["family"] == "combination"


def test_experiment_stores_oos_gate(fresh_db: Database) -> None:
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
        assert exp is not None and exp.status == "completed"
        assert exp.oos_passed in (True, False)  # gate evaluated on combined OOS
        assert exp.oos_trade_count is not None
        assert exp.result is not None and "gate" in exp.result and "out_of_sample" in exp.result


# --- suites ------------------------------------------------------------------


def test_suites_catalog_route(fresh_db: Database) -> None:
    body = _client(fresh_db).get("/experiments/suites", auth=AUTH).json()
    assert body["suites"] and body["variants"]
    assert all({"name", "variants"} <= set(s) for s in body["suites"])


def test_suite_experiment_runs_via_executor(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = new_id()
    with fresh_db.session() as session:
        session.add(
            StrategyExperiment(
                bot_instance_id=settings.bot_instance_id,
                run_id=run_id,
                status="queued",
                strategy_name="suite",
                family="suite",
                timeframe="1h",
                symbols=["BTCUSDT"],
                config={"trend": "trend_base", "range": "range_base", "breakout": "breakout_base"},
            )
        )
    execute_strategy_experiment(
        fresh_db,
        settings,
        run_id=run_id,
        spec=ExperimentSpec(
            strategy_name="suite",
            symbols=["BTCUSDT"],
            config={"trend": "trend_base", "range": "range_base", "breakout": "breakout_base"},
        ),
        fetch=_fetch(),
    )
    with fresh_db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(
            run_id, bot_instance_id=settings.bot_instance_id
        )
        assert exp is not None and exp.status == "completed"
        assert exp.oos_passed in (True, False)


@pytest.mark.slow
def test_suites_run_route_fans_out(fresh_db: Database) -> None:
    client = _client(fresh_db)
    resp = client.post("/experiments/suites/run?symbols=BTCUSDT", auth=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["suites"] == len(body["run_ids"]) >= 1
    rows = client.get("/experiments", auth=AUTH).json()["experiments"]
    suite_rows = [r for r in rows if r["run_id"] in body["run_ids"]]
    assert all(r["family"] == "suite" for r in suite_rows)
    assert all(r["status"] == "completed" for r in suite_rows)


def test_suites_run_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/experiments/suites/run").status_code == 401


# --- screen-then-combine (anti-exponential) ----------------------------------


@pytest.mark.slow
def test_variants_screen_route_fans_out_and_tags_each_run(fresh_db: Database) -> None:
    from crypto_trading_bot.strategies.suites import all_variants

    client = _client(fresh_db)
    resp = client.post("/experiments/variants/screen?symbols=BTCUSDT", auth=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    enabled = [v for v in all_variants() if v.enabled]
    assert body["variants_screened"] == len(body["run_ids"]) == len(enabled)
    rows = client.get("/experiments", auth=AUTH).json()["experiments"]
    screened = [r for r in rows if r["run_id"] in body["run_ids"]]
    # Each screen run is a single-strategy backtest tagged with its variant + family.
    assert all(r["status"] == "completed" for r in screened)
    assert {r["variant"] for r in screened} == {v.name for v in enabled}
    assert all(r["family"] in {"trend", "range", "breakout"} for r in screened)


@pytest.mark.slow
def test_screen_keeps_suites_bounded(fresh_db: Database) -> None:
    client = _client(fresh_db)
    # No screens yet → no viable set, suites fall back to the per-family cap.
    before = client.get("/experiments/suites?max_per_family=1", auth=AUTH).json()
    assert before["viable_variants"] == {}
    assert len(before["suites"]) == 1

    client.post("/experiments/variants/screen?symbols=BTCUSDT", auth=AUTH)

    after = client.get("/experiments/suites?max_per_family=2", auth=AUTH).json()
    # Whether or not the screen yields a viable set, suites stay bounded by the cap.
    assert all(len(names) <= 2 for names in after["viable_variants"].values())
    assert len(after["suites"]) <= 2**3


@pytest.mark.slow
def test_suites_run_is_bounded_by_top(fresh_db: Database) -> None:
    client = _client(fresh_db)
    client.post("/experiments/variants/screen?symbols=BTCUSDT", auth=AUTH)
    resp = client.post("/experiments/suites/run?symbols=BTCUSDT&top=1", auth=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    # top=1 → at most one variant per family → at most one suite.
    assert body["suites"] == len(body["run_ids"]) == 1


def test_viable_variants_keeps_top_screened_per_family(fresh_db: Database) -> None:
    # Seed completed screen rows directly (deterministic) and prove the top-per-family mapping.
    settings = make_settings()
    seeds = [
        ("trend_base", "trend", "10", 40),
        ("trend_high_rr", "trend", "30", 40),
        ("trend_selective", "trend", "20", 40),
        ("range_base", "range", "5", 40),
        ("breakout_base", "breakout", "-3", 0),  # no OOS trades → not viable
    ]
    with fresh_db.session() as session:
        for name, fam, oos_net, oos_trades in seeds:
            session.add(
                StrategyExperiment(
                    bot_instance_id=settings.bot_instance_id,
                    run_id=new_id(),
                    status="completed",
                    strategy_name="x",
                    family=fam,
                    variant=name,
                    timeframe="1h",
                    symbols=["BTCUSDT"],
                    config={},
                    oos_net_profit=Decimal(oos_net),
                    oos_trade_count=oos_trades,
                )
            )
    from crypto_trading_bot.dashboard.service import DashboardService

    with fresh_db.session() as session:
        svc = DashboardService(session, settings)
        viable = svc.viable_variants(per_family=2)
    assert viable["trend"] == ["trend_high_rr", "trend_selective"]  # top 2 by OOS net
    assert viable["range"] == ["range_base"]
    assert "breakout" not in viable  # zero OOS trades → excluded


def test_variants_screen_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/experiments/variants/screen").status_code == 401


# --- restart recovery (orphaned jobs) ----------------------------------------


def test_recover_requeues_and_completes_interrupted_jobs(fresh_db: Database) -> None:
    # A job left "running" by a killed worker (e.g. a redeploy) must self-heal on boot.
    from crypto_trading_bot.dashboard.experiment_jobs import recover_interrupted_experiments

    settings = make_settings()
    inst = settings.bot_instance_id
    with fresh_db.session() as session:
        session.add(
            StrategyExperiment(
                bot_instance_id=inst, run_id="stuck", status="running",
                strategy_name="ma_trend_pullback", family="trend", timeframe="1h",
                symbols=["BTCUSDT"], config={}, progress=0.77,
            )
        )
    scheduler = ExperimentScheduler(fetch=_fetch(), inline=True)  # synchronous
    n = recover_interrupted_experiments(fresh_db, settings, scheduler)
    assert n == 1
    with fresh_db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id("stuck", bot_instance_id=inst)
        assert exp is not None and exp.status == "completed"  # re-ran to completion
        assert exp.progress == 1.0


def test_recover_resubmits_previously_running_job_first(fresh_db: Database) -> None:
    # The job that was running (the one you were watching) is re-queued before the queued ones.
    from crypto_trading_bot.dashboard.experiment_jobs import recover_interrupted_experiments

    settings = make_settings()
    inst = settings.bot_instance_id
    _seed(fresh_db, inst, "q_old", "queued")
    _seed(fresh_db, inst, "the_running_one", "running")
    _seed(fresh_db, inst, "q_new", "queued")

    order: list[str] = []

    class _Recorder:
        paused = False

        def schedule(self, *, database, settings, run_id, spec) -> None:
            order.append(run_id)

        def pause(self) -> None:
            self.paused = True

    rec = _Recorder()
    recover_interrupted_experiments(fresh_db, settings, rec)
    assert order[0] == "the_running_one"  # the watched job resumes first
    assert rec.paused is True  # recovered jobs are held paused (no auto-start after redeploy)
    assert set(order) == {"q_old", "the_running_one", "q_new"}


# --- pause / resume worker ----------------------------------------------------


def _status(db: Database, inst: str, run_id: str) -> str:
    with db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=inst)
        assert exp is not None
        return exp.status


def test_scheduler_pause_resume_toggle() -> None:
    s = ExperimentScheduler(inline=False)
    assert s.is_paused() is False
    s.pause()
    assert s.is_paused() is True
    s.resume()
    assert s.is_paused() is False


def test_pause_route_persists_flag(fresh_db: Database) -> None:
    client = _client(fresh_db)
    assert client.get("/experiments", auth=AUTH).json()["paused"] is False
    assert client.post("/experiments/pause", auth=AUTH).json()["paused"] is True
    assert client.get("/experiments", auth=AUTH).json()["paused"] is True
    assert client.post("/experiments/resume", auth=AUTH).json()["paused"] is False
    assert client.get("/experiments", auth=AUTH).json()["paused"] is False


def test_pause_route_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/experiments/pause").status_code == 401


@pytest.mark.slow
def test_paused_worker_holds_jobs_until_resumed(fresh_db: Database) -> None:
    settings = make_settings()
    inst = settings.bot_instance_id
    scheduler = ExperimentScheduler(fetch=_fetch(), inline=False)
    scheduler.pause()
    run_id = _queue(fresh_db, inst, strategy="ma_trend_pullback", symbols=["BTCUSDT"])
    scheduler.schedule(
        database=fresh_db, settings=settings, run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
    )
    time.sleep(0.6)
    assert _status(fresh_db, inst, run_id) == "queued"  # held while paused

    scheduler.resume()
    deadline = time.time() + 40  # generous: the suite runs threaded tests under parallel load
    while time.time() < deadline and _status(fresh_db, inst, run_id) not in ("completed", "failed"):
        time.sleep(0.2)
    assert _status(fresh_db, inst, run_id) == "completed"  # ran to completion after resume


@pytest.mark.slow
def test_boot_restores_pause_and_holds_recovered_jobs(fresh_db: Database) -> None:
    from crypto_trading_bot.db.repositories import BotControlStateRepository

    settings = make_settings(dashboard_auth_password="secret")
    inst = settings.bot_instance_id
    with fresh_db.session() as session:
        BotControlStateRepository(session).set_flags(
            bot_instance_id=inst, experiments_paused=True
        )
    _seed(fresh_db, inst, "orphan", "running")
    scheduler = ExperimentScheduler(fetch=_fetch(), inline=False)
    create_app(
        settings, database=fresh_db, experiment_scheduler=scheduler, recover_interrupted=True
    )

    assert scheduler.is_paused() is True  # pause restored from the DB on boot
    time.sleep(0.6)
    assert _status(fresh_db, inst, "orphan") == "queued"  # re-queued but held, not run


# --- cancellation + serial worker --------------------------------------------


def _seed(db: Database, instance: str, run_id: str, status: str) -> None:
    with db.session() as session:
        session.add(
            StrategyExperiment(
                bot_instance_id=instance,
                run_id=run_id,
                status=status,
                strategy_name="ma_trend_pullback",
                family="trend",
                timeframe="1h",
                symbols=["BTCUSDT"],
                config={},
            )
        )


def test_cancel_route_cancels_queued_and_running(fresh_db: Database) -> None:
    settings = make_settings()
    inst = settings.bot_instance_id
    _seed(fresh_db, inst, "q1", "queued")
    _seed(fresh_db, inst, "r1", "running")
    _seed(fresh_db, inst, "c1", "completed")

    resp = _client(fresh_db).post("/experiments/cancel", auth=AUTH)
    assert resp.status_code == 200
    assert resp.json()["cancelled"] == 2  # queued + running

    with fresh_db.session() as session:
        repo = StrategyExperimentRepository(session)
        assert repo.by_run_id("q1", bot_instance_id=inst).status == "cancelled"
        assert repo.by_run_id("r1", bot_instance_id=inst).status == "cancelled"  # running too
        assert repo.by_run_id("c1", bot_instance_id=inst).status == "completed"  # finished kept


def test_clear_route_deletes_all_experiments(fresh_db: Database) -> None:
    settings = make_settings()
    inst = settings.bot_instance_id
    _seed(fresh_db, inst, "q1", "queued")
    _seed(fresh_db, inst, "r1", "running")
    _seed(fresh_db, inst, "c1", "completed")

    resp = _client(fresh_db).post("/experiments/clear", auth=AUTH)
    assert resp.status_code == 200 and resp.json()["deleted"] == 3
    assert _client(fresh_db).get("/experiments", auth=AUTH).json()["experiments"] == []


def test_clear_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/experiments/clear").status_code == 401


def test_running_experiment_aborts_when_cancelled_midrun(fresh_db: Database) -> None:
    settings = make_settings()
    inst = settings.bot_instance_id
    run_id = _queue(fresh_db, inst, strategy="ma_trend_pullback", symbols=["BTCUSDT"])

    def cancelling_fetch(symbols, timeframe, start, end):
        # The job is now "running"; cancel it before the backtest loop starts.
        with fresh_db.session() as session:
            StrategyExperimentRepository(session).cancel_active(bot_instance_id=inst)
        return {s: _klines(s, 120) for s in symbols}

    execute_strategy_experiment(
        fresh_db, settings, run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
        fetch=cancelling_fetch,
    )
    # It aborted cooperatively at the first progress checkpoint — never marked completed/failed.
    assert _status(fresh_db, inst, run_id) == "cancelled"


def test_cancel_requires_auth(fresh_db: Database) -> None:
    assert _client(fresh_db).post("/experiments/cancel").status_code == 401


def test_execute_skips_a_cancelled_job(fresh_db: Database) -> None:
    # A job cancelled while queued must not run when the worker reaches it.
    settings = make_settings()
    _seed(fresh_db, settings.bot_instance_id, "x1", "cancelled")
    execute_strategy_experiment(
        fresh_db,
        settings,
        run_id="x1",
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
        fetch=_fetch(),
    )
    with fresh_db.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(
            "x1", bot_instance_id=settings.bot_instance_id
        )
        assert exp is not None and exp.status == "cancelled"  # untouched, never ran


def test_default_fetch_caches_per_symbol_window(monkeypatch: pytest.MonkeyPatch) -> None:
    # A batch (same symbols/timeframe/window) must download each symbol only once.
    import crypto_trading_bot.dashboard.experiment_jobs as ej

    ej._kline_cache.clear()
    calls: list[str] = []

    def fake_fetch_all_klines(client, symbol, timeframe, *, start, end, pace_seconds):
        calls.append(symbol)
        return _klines(symbol, 5)

    class _FakeClient:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ej, "fetch_all_klines", fake_fetch_all_klines)
    monkeypatch.setattr(ej, "BybitPublicMarketData", lambda **kw: _FakeClient())

    start = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(3):  # three "jobs" in the same batch
        ej.default_experiment_fetch(["BTCUSDT", "ETHUSDT"], Timeframe.h1, start, None)
    assert sorted(calls) == ["BTCUSDT", "ETHUSDT"]  # each fetched once, not 3 times
    ej._kline_cache.clear()


@pytest.mark.slow
def test_serial_worker_runs_queued_jobs(fresh_db: Database) -> None:
    # The non-inline scheduler runs queued jobs through its background worker, in order.
    settings = make_settings()
    scheduler = ExperimentScheduler(fetch=_fetch(), inline=False)
    for rid in ("w1", "w2"):
        _seed(fresh_db, settings.bot_instance_id, rid, "queued")
        scheduler.schedule(
            database=fresh_db,
            settings=settings,
            run_id=rid,
            spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
        )

    deadline = time.time() + 40  # generous under parallel-suite load
    while time.time() < deadline:
        with fresh_db.session() as session:
            repo = StrategyExperimentRepository(session)
            done = [
                repo.by_run_id(r, bot_instance_id=settings.bot_instance_id).status
                for r in ("w1", "w2")
            ]
        if all(s in ("completed", "failed") for s in done):
            break
        time.sleep(0.2)
    assert all(s == "completed" for s in done)
