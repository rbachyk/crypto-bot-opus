"""P2L - runner event adoption (no polling) + live universe health feed.

Backtest/carry runners publish backtest.runner.* onto the shared bus so the dashboard updates over
SSE; the template no longer polls. The daily health check can read live public 24h volume (best
effort) without ever re-selecting the frozen universe. Offline only - no private Bybit calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.carry_jobs import CarryRunParams, execute_carry_run
from crypto_trading_bot.dashboard.events import EVENT_TYPES, EventBus
from crypto_trading_bot.dashboard.experiment_jobs import (
    ExperimentSpec,
    execute_strategy_experiment,
)
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.health_feed import (
    LiveLiquiditySignals,
    build_health_inputs,
    fetch_live_signals,
)
from crypto_trading_bot.research.universe_health import HealthState, evaluate_universe_health
from tests.conftest import alembic_config, make_settings
from tests.dashboard.test_carry_runs import _fake_fetch, _queue_run
from tests.dashboard.test_experiments import _fetch, _queue

pytestmark = pytest.mark.unit
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'p2l.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


class _CollectingSink:
    """Records emitted events for assertions (matches the EventSink protocol)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event_type: str, **payload: object) -> None:
        self.events.append((event_type, payload))

    def types(self) -> list[str]:
        return [t for t, _ in self.events]


# --- runner events ----------------------------------------------------------


def test_experiment_emits_runner_lifecycle_events(fresh_db: Database) -> None:
    settings = make_settings()
    symbols = ["BTCUSDT", "ETHUSDT"]
    run_id = _queue(
        fresh_db, settings.bot_instance_id, strategy="ma_trend_pullback", symbols=symbols
    )
    sink = _CollectingSink()
    execute_strategy_experiment(
        fresh_db, settings, run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=symbols),
        fetch=_fetch(), event_sink=sink,
    )
    types = sink.types()
    assert "backtest.runner.started" in types
    assert "backtest.runner.completed" in types
    # Every event carries the runner_id so the dashboard can scope updates.
    assert all(p.get("runner_id") == run_id for _, p in sink.events)


def test_experiment_failure_emits_failed_event(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = _queue(fresh_db, settings.bot_instance_id, strategy="ma_trend_pullback",
                    symbols=["BTCUSDT"])

    def empty_fetch(symbols, timeframe, start, end):  # type: ignore[no-untyped-def]
        return {}

    sink = _CollectingSink()
    execute_strategy_experiment(
        fresh_db, settings, run_id=run_id,
        spec=ExperimentSpec(strategy_name="ma_trend_pullback", symbols=["BTCUSDT"]),
        fetch=empty_fetch, event_sink=sink,
    )
    assert "backtest.runner.failed" in sink.types()
    assert "backtest.runner.completed" not in sink.types()


def test_carry_emits_runner_events(fresh_db: Database) -> None:
    settings = make_settings()
    run_id = _queue_run(fresh_db, settings.bot_instance_id)
    sink = _CollectingSink()
    execute_carry_run(
        fresh_db, settings, run_id=run_id, params=CarryRunParams(),
        fetch=_fake_fetch(120, "0.0002"), event_sink=sink,
    )
    assert "backtest.runner.started" in sink.types()
    assert "backtest.runner.completed" in sink.types()


def test_runner_event_types_include_terminal_states() -> None:
    for t in ("backtest.runner.started", "backtest.runner.progress", "backtest.runner.completed",
              "backtest.runner.failed", "backtest.runner.paused", "backtest.runner.resumed",
              "paper.runner.completed", "demo.runner.locked"):
        assert t in EVENT_TYPES


def test_paused_resumed_events_emitted_by_scheduler() -> None:
    from crypto_trading_bot.dashboard.experiment_jobs import ExperimentScheduler

    bus = EventBus()
    sub = bus.subscribe()
    sched = ExperimentScheduler(inline=True, event_sink=bus)
    sched.pause()
    sched.resume()
    drained = [sub.queue.get_nowait().event_type for _ in range(sub.queue.qsize())]
    assert "backtest.runner.paused" in drained and "backtest.runner.resumed" in drained


# --- live health feed -------------------------------------------------------


def test_fetch_live_signals_best_effort_when_provider_errors() -> None:
    def boom() -> dict[str, float]:
        raise RuntimeError("network down")

    sig = fetch_live_signals(["BTCUSDT"], boom)
    assert sig.has_live_data is False and sig.turnover_24h == {}


def test_build_health_inputs_disables_on_extreme_live_drop() -> None:
    signals = LiveLiquiditySignals(
        turnover_24h={"FOOUSDT": Decimal(10_000)}, inactive_symbols=frozenset(),
        stale_symbols=frozenset(),
    )
    inputs = build_health_inputs(["FOOUSDT"], {"FOOUSDT": 1_000_000.0}, signals)
    report = evaluate_universe_health(universe_id="u", symbols=["FOOUSDT"], inputs=inputs)
    h = report.health[0]
    assert h.state == HealthState.disabled_for_new_entries
    assert h.allows_existing_management is True  # never force-closes


def test_offline_health_inputs_are_all_healthy() -> None:
    # No live data -> baseline abstains, so nothing is falsely disabled.
    signals = fetch_live_signals(["AUSDT", "BUSDT"], dict)
    inputs = build_health_inputs(["AUSDT", "BUSDT"], {"AUSDT": 1e6, "BUSDT": 1e6}, signals)
    report = evaluate_universe_health(universe_id="u", symbols=["AUSDT", "BUSDT"], inputs=inputs)
    assert {h.state for h in report.health} == {HealthState.healthy}


def test_symbol_absent_from_live_tickers_is_inactive() -> None:
    sig = fetch_live_signals(
        ["AUSDT", "GONEUSDT"], lambda: {"AUSDT": 5_000_000.0}
    )
    assert "GONEUSDT" in sig.inactive_symbols
    inputs = build_health_inputs(["AUSDT", "GONEUSDT"], {"AUSDT": 1e6, "GONEUSDT": 1e6}, sig)
    by = {i.symbol: i for i in inputs}
    assert by["GONEUSDT"].trading_active is False


def test_health_feed_never_re_selects_universe() -> None:
    symbols = [f"SYM{i:02d}USDT" for i in range(50)]
    sig = fetch_live_signals(symbols, lambda: {s: 1.0 for s in symbols})  # tiny live volume
    inputs = build_health_inputs(symbols, {s: 1e9 for s in symbols}, sig)  # huge baseline
    report = evaluate_universe_health(universe_id="u", symbols=symbols, inputs=inputs)
    assert report.symbols == symbols  # membership unchanged despite all-degraded


# --- dashboard template: polling fully removed ------------------------------


def _html() -> str:
    return _TEMPLATE.read_text()


def test_dashboard_has_no_polling_loops_anywhere() -> None:
    html = _html()
    assert "setInterval" not in html  # the 6s topbar/experiments/carry poller is gone
    assert "setTimeout(load" not in html  # per-action one-shot pollers gone
    assert "new EventSource(" in html


def test_dashboard_subscribes_runner_events_and_refreshes_pages() -> None:
    html = _html()
    assert "RUNNER_EVENT_TYPES" in html and "onRunnerEvent" in html
    assert "backtest.runner" in html.replace("'", "").replace('"', "") or "'.runner.'" in html


def test_dashboard_has_live_health_button() -> None:
    html = _html()
    assert 'id="wf-health-btn"' in html and "universe/health-check" in html


# --- API: health-check endpoint (offline baseline) --------------------------


def test_universe_health_check_endpoint_offline_is_baseline(tmp_path: Path) -> None:
    import json

    from starlette.testclient import TestClient

    from crypto_trading_bot.dashboard.app import create_app
    from crypto_trading_bot.research.service import ResearchWorkflowService
    from crypto_trading_bot.research.steps import StepContext

    url = f"sqlite:///{tmp_path / 'hc.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    hist = tmp_path / "historical"
    hist.mkdir()
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", historical_dir=hist, min_download_days=1,
        allow_synthetic_download=True,  # offline: no real client -> empty turnover provider
    )
    research = ResearchWorkflowService(
        db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True,
        required_universe_size=2, historical_root=hist, event_sink=EventBus(),
    )
    app = create_app(settings, database=db, research_service=research)
    client = TestClient(app)
    auth = ("admin", "secret")
    run_id = client.post("/api/research/workflows", auth=auth).json()["run_id"]
    # Write a frozen versioned universe artifact directly (skip the heavy build chain).
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "universe_50_versioned.json").write_text(json.dumps({
        "universe_id": f"{run_id}:stable_90d", "symbols": ["BTCUSDT", "ETHUSDT"],
        "liquidity_baselines": {"BTCUSDT": 1e9, "ETHUSDT": 1e9},
    }))
    body = client.post(
        f"/api/research/workflows/{run_id}/universe/health-check", auth=auth
    ).json()
    assert body["available"] is True and body["live_data"] is False  # offline -> baseline
    assert body["health"]["symbols"] == ["BTCUSDT", "ETHUSDT"]  # never re-selects
    states = {h["state"] for h in body["health"]["health"]}
    assert states == {"healthy"}  # no live data -> nothing falsely disabled
    db.dispose()


# --- safety -----------------------------------------------------------------


def test_p2l_modules_make_no_private_bybit_calls() -> None:
    import crypto_trading_bot.research.health_feed as feed_mod

    src = Path(feed_mod.__file__).read_text()  # type: ignore[arg-type]
    assert "BybitDemoExecutionClient" not in src
    assert "BybitPrivateWebSocket" not in src
    assert "exchange.bybit" not in src
