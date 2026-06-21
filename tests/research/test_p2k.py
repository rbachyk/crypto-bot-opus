"""P2K - event-driven dashboard + stable versioned universe policy.

Covers: the event bus + SSE stream (no polling), job lifecycle events, cancel/delete events, the
three universe tiers (test 24h / research 30d / stable 90d), the versioned universe artifact, the
daily health check that never re-selects, the Universe Gate + demo-eligibility (demo stays locked),
and the dashboard template's removal of polling. Offline only - no private Bybit calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from starlette.testclient import TestClient
from tests.conftest import alembic_config, make_settings

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.dashboard.events import EVENT_TYPES, EventBus
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.universe_gate import demo_universe_ready, evaluate_universe_gate
from crypto_trading_bot.research.universe_health import (
    HealthState,
    SymbolHealthInput,
    evaluate_symbol_health,
    evaluate_universe_health,
)
from crypto_trading_bot.research.universe_policy import (
    SymbolLiquidity,
    UniverseSource,
    UniverseTier,
    build_universe,
    liquidity_from_candles,
)
from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep

pytestmark = pytest.mark.unit
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


# --- event bus --------------------------------------------------------------


def test_event_bus_emits_and_replays_with_required_payload_fields() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    bus.emit("job.progress", run_id="r1", job_id="j1", step_id="DATA_VALIDATION",
             status="RUNNING", progress_percent=42, message="Downloading 7/50")
    ev = sub.queue.get_nowait()
    d = ev.to_dict()
    for field in ("event_id", "event_type", "created_at", "run_id", "job_id", "step_id",
                  "status", "progress_percent", "message"):
        assert field in d
    assert d["event_type"] == "job.progress" and d["progress_percent"] == 42
    # And it is in the replay buffer for a (re)connecting client.
    assert any(e.event_type == "job.progress" for e in bus.recent("r1"))


def test_event_bus_filters_by_run_id() -> None:
    bus = EventBus()
    sub = bus.subscribe(run_id="r1")
    bus.emit("job.progress", run_id="r2", job_id="x")  # different run -> not delivered
    bus.emit("job.progress", run_id="r1", job_id="y")
    got = [sub.queue.get_nowait().run_id for _ in range(sub.queue.qsize())]
    assert got == ["r1"]


def test_canonical_event_types_present() -> None:
    for t in ("job.queued", "job.started", "job.progress", "job.passed", "job.failed",
              "job.cancel_requested", "job.cancelled", "job.deleted", "workflow.created",
              "demo.runner.locked"):
        assert t in EVENT_TYPES


# --- universe policy: three tiers -------------------------------------------


def _liq(symbol: str, qv: float, *, days: int = 120, continuity: float = 1.0) -> SymbolLiquidity:
    return SymbolLiquidity(
        symbol=symbol, quote_volume_90d=Decimal(str(qv)), quote_volume_30d=Decimal(str(qv / 3)),
        median_daily_quote_volume_90d=Decimal(str(qv / 90)), continuity_score_90d=continuity,
        days_available=days, trading_active=True,
    )


def _universe(symbols: int) -> list[SymbolLiquidity]:
    base = [_liq("BTCUSDT", 9e9), _liq("ETHUSDT", 8e9)]
    base += [_liq(f"SYM{i:02d}USDT", 1e6 + i) for i in range(symbols - 2)]
    return base


def test_test_24h_universe_is_marked_test_only_and_not_demo_live() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.test_24h, lookback_days=1)
    assert u.source == UniverseSource.test_24h_liquidity.value
    assert u.is_demo_live_eligible is False


def test_stable_90d_universe_is_demo_live_eligible() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.stable_90d, lookback_days=120)
    assert u.source == UniverseSource.stable_90d_liquidity.value
    assert u.is_demo_live_eligible is True
    assert u.btc_eth_included is True
    assert u.symbols[:2] == ["BTCUSDT", "ETHUSDT"]  # market context first


def test_research_30d_universe_is_research_only_not_demo_live() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.research_30d, lookback_days=30)
    assert u.source == UniverseSource.research_30d.value
    assert u.is_demo_live_eligible is False


def test_stable_90d_requested_but_short_history_degrades_to_30d_fallback() -> None:
    # Requested stable_90d but only ~40 days available -> research-only fallback, warned.
    short = [_liq("BTCUSDT", 9e9, days=40), _liq("ETHUSDT", 8e9, days=40),
             _liq("SOLUSDT", 7e9, days=40)]
    u = build_universe(short, size=3, tier=UniverseTier.stable_90d, lookback_days=40)
    assert u.source == UniverseSource.stable_30d_fallback.value
    assert u.is_demo_live_eligible is False
    assert any("30d fallback" in w for w in u.warnings)


def test_versioned_universe_artifact_has_required_fields() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.stable_90d, lookback_days=120)
    d = u.to_dict()
    for field in ("universe_id", "created_at", "source", "lookback_days", "symbols",
                  "ranking_method", "liquidity_score_components", "included_symbols",
                  "excluded_symbols", "exclusion_reasons", "btc_eth_included",
                  "is_demo_live_eligible"):
        assert field in d


def test_stable_90d_excludes_symbols_with_insufficient_history() -> None:
    syms = [_liq("BTCUSDT", 9e9), _liq("ETHUSDT", 8e9), _liq("NEWUSDT", 9.9e9, days=20)]
    u = build_universe(syms, size=3, tier=UniverseTier.stable_90d, lookback_days=120)
    # NEWUSDT outranks by volume but only has 20 days -> excluded; universe falls short of 3.
    assert "NEWUSDT" in u.excluded_symbols
    assert u.exclusion_reasons["NEWUSDT"] == "insufficient_history_for_90d"
    assert u.passed is False


def test_liquidity_from_candles_uses_downloaded_data() -> None:
    t0 = datetime(2024, 1, 1, tzinfo=UTC)
    candles = [
        Kline(
            exchange=Exchange.bybit, symbol="BTCUSDT", timeframe=Timeframe.m1,
            open_time=t0 + timedelta(minutes=i), close_time=t0 + timedelta(minutes=i + 1),
            open=Decimal(1), high=Decimal(1), low=Decimal(1), close=Decimal(1),
            volume=Decimal(2), turnover=Decimal(100),
        )
        for i in range(200)
    ]
    liq = liquidity_from_candles("BTCUSDT", candles, lookback_days=90)
    assert liq.quote_volume_90d == Decimal(100 * 200)
    assert liq.symbol == "BTCUSDT"


# --- daily health (never re-selects) ----------------------------------------


def test_daily_health_does_not_change_selected_50() -> None:
    symbols = [f"SYM{i:02d}USDT" for i in range(50)]
    inputs = [SymbolHealthInput(symbol=s, baseline_median_daily_quote_volume=Decimal(1000),
                                quote_volume_24h=Decimal(10)) for s in symbols]  # all dropped hard
    report = evaluate_universe_health(universe_id="u1", symbols=symbols, inputs=inputs)
    assert report.symbols == symbols  # membership unchanged
    assert len(report.health) == 50


def test_degraded_symbol_disables_new_entries_but_keeps_existing_management() -> None:
    # 24h volume far below baseline -> extreme liquidity drop -> no new entries, but never closes.
    inp = SymbolHealthInput(
        symbol="FOOUSDT", baseline_median_daily_quote_volume=Decimal(1_000_000),
        quote_volume_24h=Decimal(10_000),  # 1% of baseline
    )
    h = evaluate_symbol_health(inp)
    assert h.state == HealthState.disabled_for_new_entries
    assert h.allows_new_entries is False
    assert h.allows_existing_management is True  # health never force-closes


def test_mild_degradation_still_allows_new_entries() -> None:
    inp = SymbolHealthInput(
        symbol="FOOUSDT", baseline_median_daily_quote_volume=Decimal(1_000_000),
        quote_volume_24h=Decimal(450_000), recent_missing_candle_pct=0.08,
    )
    h = evaluate_symbol_health(inp)
    assert h.state == HealthState.degraded and h.allows_new_entries is True


# --- universe gate + demo eligibility (demo stays locked) -------------------


def test_universe_gate_passes_for_research_30d_but_demo_not_ready() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.research_30d, lookback_days=30)
    gate = evaluate_universe_gate(u, required_size=3)
    assert gate.passed is True  # research-only universe satisfies the research gate
    assert gate.demo_universe_ready is False  # but is NOT demo/live ready
    assert demo_universe_ready(u, required_size=3) is False


def test_demo_universe_ready_only_for_stable_90d_eligible() -> None:
    u = build_universe(_universe(3), size=3, tier=UniverseTier.stable_90d, lookback_days=120)
    assert evaluate_universe_gate(u, required_size=3).demo_universe_ready is True
    assert demo_universe_ready(u, required_size=3) is True


def test_demo_gate_remains_locked_regardless_of_universe() -> None:
    # P2K never enables demo: the demo/mainnet steps are not implemented.
    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


# --- dashboard template: no polling, controls, universe panel ---------------


def _html() -> str:
    return _TEMPLATE.read_text()


def test_dashboard_has_no_workflow_polling_and_uses_event_source() -> None:
    html = _html()
    assert "new EventSource(" in html  # server-pushed updates
    assert "wfStartPoll" not in html and "WF_POLL" not in html  # old 5s poller removed
    # No setInterval drives the workflow view any more.
    assert "if(CURRENT==='workflow') wfRefresh()" not in html.replace(" ", "")


def test_dashboard_exposes_control_buttons_with_disabled_pause_resume() -> None:
    html = _html()
    assert 'id="wf-job-cancel"' in html and 'id="wf-job-delete"' in html
    assert 'id="wf-job-pause"' in html and "not_supported_for_this_step_yet" in html
    assert 'id="wf-job-resume"' in html


def test_dashboard_has_universe_panel_and_connection_status() -> None:
    html = _html()
    assert 'id="wf-conn"' in html  # connection status
    assert 'id="wf-universe-panel"' in html and 'id="wf-universe-info"' in html


# --- safety -----------------------------------------------------------------


def test_p2k_modules_make_no_private_bybit_calls() -> None:
    import crypto_trading_bot.dashboard.events as events_mod
    import crypto_trading_bot.research.universe_gate as gate_mod
    import crypto_trading_bot.research.universe_health as health_mod
    import crypto_trading_bot.research.universe_policy as policy_mod

    for mod in (events_mod, policy_mod, health_mod, gate_mod):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src


# --- API: SSE stream + job lifecycle events + cancel/delete -----------------


@dataclass
class _Ctx:
    client: TestClient
    research: ResearchWorkflowService


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[_Ctx]:
    url = f"sqlite:///{tmp_path / 'p2k.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    hist = tmp_path / "historical"
    hist.mkdir()
    bus = EventBus()
    sctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=hist, download_universe_size=2, min_download_days=1,
        allow_synthetic_download=True,
    )
    research = ResearchWorkflowService(
        db, bot_instance_id=settings.bot_instance_id, artifacts_dir=tmp_path / "runs",
        context=sctx, inline_jobs=True, required_universe_size=2, historical_root=hist,
        event_sink=bus,
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield _Ctx(TestClient(app), research)
    finally:
        db.dispose()


_AUTH = ("admin", "secret")


def _create_run(ctx: _Ctx) -> str:
    run_id = ctx.client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    ctx.research.set_params(run_id, start_date="2024-01-01", end_date="2024-02-20")
    return run_id


def _replay_event_types(ctx: _Ctx, run_id: str | None = None) -> list[str]:
    path = "/api/events/stream?replay_only=1"
    if run_id:
        path = f"/api/research/workflows/{run_id}/events?replay_only=1"
    r = ctx.client.get(path, auth=_AUTH)
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    return [ln[len("event: "):] for ln in r.text.splitlines() if ln.startswith("event: ")]


def test_sse_stream_exists_and_replays_job_lifecycle_events(ctx: _Ctx) -> None:
    run_id = _create_run(ctx)
    ctx.client.post(f"/api/research/workflows/{run_id}/steps/SYMBOL_DISCOVERY/run", auth=_AUTH)
    ctx.research.executor.drain()
    types = _replay_event_types(ctx, run_id)
    for t in ("workflow.created", "job.queued", "job.started", "job.progress",
              "job.passed", "workflow.step.passed"):
        assert t in types


def test_cancel_emits_cancel_requested_or_cancelled(ctx: _Ctx) -> None:
    run_id = _create_run(ctx)
    job_id = ctx.client.post(
        f"/api/research/workflows/{run_id}/steps/SYMBOL_DISCOVERY/run", auth=_AUTH
    ).json()["job_id"]  # queued, not drained
    ctx.client.post(f"/api/research/workflows/{run_id}/jobs/{job_id}/cancel", auth=_AUTH)
    assert "job.cancelled" in _replay_event_types(ctx, run_id)


def test_delete_job_removes_it_and_emits_event(ctx: _Ctx) -> None:
    run_id = _create_run(ctx)
    job_id = ctx.client.post(
        f"/api/research/workflows/{run_id}/steps/SYMBOL_DISCOVERY/run", auth=_AUTH
    ).json()["job_id"]
    ctx.research.executor.drain()  # finish it
    r = ctx.client.delete(f"/api/research/workflows/{run_id}/jobs/{job_id}", auth=_AUTH)
    assert r.status_code == 200 and r.json()["status"] == "DELETED"
    assert ctx.client.get(f"/api/research/workflows/{run_id}/jobs", auth=_AUTH).json()["jobs"] == []
    assert "job.deleted" in _replay_event_types(ctx, run_id)


def test_pause_resume_endpoints_are_disabled_with_reason(ctx: _Ctx) -> None:
    run_id = _create_run(ctx)
    job_id = ctx.client.post(
        f"/api/research/workflows/{run_id}/steps/SYMBOL_DISCOVERY/run", auth=_AUTH
    ).json()["job_id"]
    for action in ("pause", "resume"):
        r = ctx.client.post(
            f"/api/research/workflows/{run_id}/jobs/{job_id}/{action}", auth=_AUTH
        )
        assert r.status_code == 409
        assert "not_supported_for_this_step_yet" in r.json()["detail"]


def test_operational_readiness_reports_event_stream(ctx: _Ctx) -> None:
    r = ctx.research.operational_readiness()
    names = {i["name"]: i for i in r["items"]}  # type: ignore[index]
    assert "event_stream" in names
    assert names["event_stream"]["status"] == "PASS"  # bus is wired


def test_universe_panel_endpoint_exposes_source_and_eligibility(ctx: _Ctx) -> None:
    # Drive the offline chain through UNIVERSE_SELECTION so the versioned universe artifact exists.
    ctx.research.context.synthetic_bars = 7300
    run_id = _create_run(ctx)
    for step in ("SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD",
                 "DOWNLOAD_VALIDATION", "DATA_VALIDATION", "UNIVERSE_SELECTION"):
        ctx.client.post(f"/api/research/workflows/{run_id}/steps/{step}/run", auth=_AUTH)
        ctx.research.executor.drain()
    body = ctx.client.get(f"/api/research/workflows/{run_id}/universe", auth=_AUTH).json()
    assert body["available"] is True
    assert "source" in body["universe"] and "lookback_days" in body["universe"]
    assert "is_demo_live_eligible" in body["universe"]
    assert body["health"]["symbols"] == body["universe"]["symbols"]  # health never re-selects
