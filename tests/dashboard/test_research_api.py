"""Research workflow API: 202 enqueue, jobs/cancel, blocked-step 409, no auto-promote."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext
from tests.conftest import alembic_config, make_settings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

AUTH = ("admin", "secret")
pytestmark = pytest.mark.unit
_ACQUISITION = [
    "SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD", "DOWNLOAD_VALIDATION",
]
_IMPLEMENTED = [
    *_ACQUISITION,
    "DATA_VALIDATION", "UNIVERSE_SELECTION", "MULTI_TIMEFRAME_BUILD", "CANDIDATE_GENERATION",
    "DATASET_EVIDENCE_GATE", "THRESHOLD_DIAGNOSTICS", "ML_READINESS_GATE",
]


@dataclass
class Ctx:
    client: TestClient
    research: ResearchWorkflowService

    def enqueue(self, run_id: str, step: str) -> dict:
        r = self.client.post(f"/api/research/workflows/{run_id}/steps/{step}/run", auth=AUTH)
        return {"status_code": r.status_code, "body": r.json()}

    def run(self, run_id: str, step: str) -> dict:
        """Enqueue a step and synchronously drain the inline worker (test helper)."""
        out = self.enqueue(run_id, step)
        self.research.executor.drain()
        return out

    def prereqs(self, run_id: str) -> None:
        """Run the four offline acquisition steps so DATA_VALIDATION becomes enabled (P2H)."""
        self.research.set_params(run_id, start_date="2024-01-01", end_date="2024-02-20")
        for step in ("SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD",
                     "DOWNLOAD_VALIDATION"):
            self.run(run_id, step)

    def get(self, path: str) -> dict:
        return self.client.get(path, auth=AUTH).json()


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    url = f"sqlite:///{tmp_path / 'api.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    hist = tmp_path / "historical"
    hist.mkdir()
    sctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=hist, download_universe_size=2, min_download_days=1,
        allow_synthetic_download=True,
    )
    research = ResearchWorkflowService(
        db, bot_instance_id=settings.bot_instance_id, artifacts_dir=tmp_path / "runs",
        context=sctx, inline_jobs=True,
            required_universe_size=2, historical_root=hist,
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield Ctx(TestClient(app), research)
    finally:
        db.dispose()


def _create(ctx: Ctx) -> str:
    run_id = ctx.client.post("/api/research/workflows", auth=AUTH).json()["run_id"]
    # HISTORICAL_DOWNLOAD now requires an explicit >= 30-day range (P2J-fix).
    ctx.research.set_params(run_id, start_date="2024-01-01", end_date="2024-02-20")
    return run_id


def _create_ready(ctx: Ctx) -> str:
    """Create a run and run the acquisition prereqs so DATA_VALIDATION is enabled."""
    run_id = _create(ctx)
    ctx.prereqs(run_id)
    return run_id


def test_research_api_requires_auth(ctx: Ctx) -> None:
    assert ctx.client.get("/api/research/workflows").status_code == 401
    assert ctx.client.post("/api/research/workflows").status_code == 401


def test_create_workflow_starts_with_only_symbol_discovery_enabled(ctx: Ctx) -> None:
    run = ctx.client.post("/api/research/workflows", auth=AUTH).json()
    by_id = {s["step"]: s for s in run["steps"]}
    assert by_id["SYMBOL_DISCOVERY"]["enabled"] is True
    assert by_id["DATA_VALIDATION"]["enabled"] is False  # gated behind acquisition (P2H)
    assert by_id["DATA_VALIDATION"]["blocked_reason"] == "requires_DOWNLOAD_VALIDATION_passed"
    assert by_id["MAINNET_GATE"]["enabled"] is False and by_id["MAINNET_GATE"]["blocked_reason"]


def test_run_step_returns_202_with_job_id(ctx: Ctx) -> None:
    run_id = _create(ctx)
    out = ctx.enqueue(run_id, "SYMBOL_DISCOVERY")
    assert out["status_code"] == 202
    assert out["body"]["job_id"] and out["body"]["status"] == "QUEUED"


def test_blocked_step_returns_409_and_creates_no_job(ctx: Ctx) -> None:
    run_id = _create(ctx)
    out = ctx.enqueue(run_id, "UNIVERSE_SELECTION")
    assert out["status_code"] == 409
    assert "requires_DATA_VALIDATION_passed" in out["body"]["detail"]
    assert ctx.get(f"/api/research/workflows/{run_id}/jobs")["jobs"] == []


def test_cannot_start_second_job_while_one_active(ctx: Ctx) -> None:
    run_id = _create(ctx)
    ctx.enqueue(run_id, "SYMBOL_DISCOVERY")  # queued, not drained -> still active
    out = ctx.enqueue(run_id, "SYMBOL_DISCOVERY")
    assert out["status_code"] == 409 and "active" in out["body"]["detail"]


def test_run_step_does_not_auto_run_the_next(ctx: Ctx) -> None:
    run_id = _create(ctx)
    ctx.run(run_id, "SYMBOL_DISCOVERY")
    run = ctx.get(f"/api/research/workflows/{run_id}")
    by_id = {s["step"]: s for s in run["steps"]}
    assert by_id["SYMBOL_DISCOVERY"]["status"] == "PASSED"
    assert by_id["SYMBOL_SELECTION"]["enabled"] is True
    assert by_id["SYMBOL_SELECTION"]["status"] == "NOT_STARTED"  # not auto-run


def test_jobs_and_artifacts_and_gates_endpoints(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    jobs = ctx.get(f"/api/research/workflows/{run_id}/jobs")["jobs"]
    assert jobs and jobs[0]["status"] == "PASSED" and jobs[0]["progress_percent"] == 100
    arts = ctx.get(f"/api/research/workflows/{run_id}/artifacts")["artifacts"]
    quality = next(a for a in arts if a["name"] == "historical_quality_report.json")
    assert quality["step_id"] == "DATA_VALIDATION"
    assert quality["created_by_job_id"] and quality["size_bytes"]
    assert quality["current"] is True and quality["superseded"] is False
    gates = ctx.get(f"/api/research/workflows/{run_id}/gates")["summary"]
    assert "ml_ready" in gates


def test_cancel_queued_job_marks_cancelled(ctx: Ctx) -> None:
    run_id = _create(ctx)
    job_id = ctx.enqueue(run_id, "SYMBOL_DISCOVERY")["body"]["job_id"]  # queued, not drained
    out = ctx.client.post(
        f"/api/research/workflows/{run_id}/jobs/{job_id}/cancel", auth=AUTH
    ).json()
    assert out["status"] == "CANCELLED"
    run = ctx.get(f"/api/research/workflows/{run_id}")
    assert {s["step"]: s for s in run["steps"]}["SYMBOL_DISCOVERY"]["status"] == "CANCELLED"


def test_ml_readiness_via_api_not_ready_keeps_ml_training_locked(ctx: Ctx) -> None:
    ctx.research.context.synthetic_bars = 7300  # warm the full chain
    run_id = _create(ctx)
    for step in _IMPLEMENTED:
        ctx.run(run_id, step)
    gates = ctx.get(f"/api/research/workflows/{run_id}/gates")["summary"]
    assert gates["ml_ready"] is False
    run = ctx.get(f"/api/research/workflows/{run_id}")
    ml = {s["step"]: s for s in run["steps"]}["ML_TRAINING"]
    # On the tiny synthetic fixture Gate A also fails, so that is the first reported blocker.
    assert ml["enabled"] is False and ml["blocked_reason"] == "requires_gate_a_passed"


# --- P2D: preflight, validation, reaper, preview, resume ---------------------


def test_preflight_endpoint_reports_checks(ctx: Ctx) -> None:
    body = ctx.get("/api/research/preflight?universe_size=50")
    assert body["passed"] is True
    names = {c["name"] for c in body["checks"]}
    assert {"input_path_valid", "universe_size_fixed_50", "no_live_exchange_calls"} <= names


def test_preflight_endpoint_flags_bad_universe(ctx: Ctx) -> None:
    body = ctx.get("/api/research/preflight?universe_size=10")
    assert body["passed"] is False
    check = next(c for c in body["checks"] if c["name"] == "universe_size_fixed_50")
    assert check["passed"] is False


def test_create_rejects_universe_not_50(ctx: Ctx) -> None:
    r = ctx.client.post("/api/research/workflows?universe_size=10", auth=AUTH)
    assert r.status_code == 400 and "universe_size" in r.json()["detail"]


def test_create_rejects_arbitrary_path(ctx: Ctx) -> None:
    r = ctx.client.post(
        "/api/research/workflows?input_data_path=/etc", auth=AUTH
    )
    assert r.status_code == 400


def test_reap_stale_endpoint_returns_count(ctx: Ctx) -> None:
    body = ctx.client.post("/api/research/jobs/reap-stale", auth=AUTH).json()
    assert "stale_jobs_count" in body and body["reaped_count"] == 0
    # The list endpoint surfaces reaper status for the dashboard.
    reaper = ctx.get("/api/research/workflows")["reaper"]
    assert "stale_jobs_count" in reaper


def test_workflow_list_summary_exposes_active_job(ctx: Ctx) -> None:
    run_id = _create(ctx)
    ctx.enqueue(run_id, "SYMBOL_DISCOVERY")  # queued, active
    summary = next(
        r for r in ctx.get("/api/research/workflows")["workflows"] if r["run_id"] == run_id
    )
    assert summary["active_job"]["status"] == "QUEUED"
    assert "ml_ready" in summary and "current_step" in summary


def test_artifact_preview_endpoint_returns_json(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    body = ctx.get(
        f"/api/research/workflows/{run_id}/artifacts/historical_quality_report.json/preview"
    )
    assert body["type"] == "json" and isinstance(body["content"], dict)


def test_artifact_preview_endpoint_rejects_traversal(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    r = ctx.client.get(
        f"/api/research/workflows/{run_id}/artifacts/..%2Fsecret.json/preview", auth=AUTH
    )
    assert r.status_code in (400, 404)


def test_artifact_metadata_endpoint(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    body = ctx.get(
        f"/api/research/workflows/{run_id}/artifacts/historical_quality_report.json/metadata"
    )
    assert body["step_id"] == "DATA_VALIDATION" and body["current"] is True


# --- P2E: discovery, coverage, worker, Gate A, dry-run -----------------------


def test_historical_discover_endpoint(ctx: Ctx, tmp_path: Path) -> None:
    (tmp_path / "historical" / "BTCUSDT.csv").write_text(
        "timestamp,open,high,low,close,volume\n2024-01-01T00:00:00+00:00,1,1,1,1,5\n"
    )
    body = ctx.get("/api/research/historical-data/discover")
    assert body["files_found"] == 1 and "BTCUSDT" in body["symbols_found"]


def test_historical_coverage_endpoint(ctx: Ctx) -> None:
    body = ctx.get("/api/research/historical-data/coverage?start=2024-01-01&end=2024-03-01")
    assert "can_build_universe_50" in body and body["date_range_days"] == 60


def test_worker_status_endpoint(ctx: Ctx) -> None:
    body = ctx.get("/api/research/worker/status")
    assert body["worker_required_for_long_steps"] is True
    assert "active_worker_detected" in body and "stale_jobs_count" in body


def test_gates_endpoint_includes_gate_a(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    gates = ctx.get(f"/api/research/workflows/{run_id}/gates")
    assert "gate_a" in gates and gates["gate_a"]["gate_a_passed"] is False
    assert "gate_a_blockers" in gates["summary"]


def test_dry_run_blocked_before_multi_timeframe(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    r = ctx.client.post(
        f"/api/research/workflows/{run_id}/candidate-generation/dry-run", auth=AUTH
    )
    assert r.status_code == 409


def test_dry_run_after_multi_timeframe(ctx: Ctx) -> None:
    ctx.research.context.synthetic_bars = 7300  # warm the multi-timeframe gate
    run_id = _create_ready(ctx)
    for step in ("DATA_VALIDATION", "UNIVERSE_SELECTION", "MULTI_TIMEFRAME_BUILD"):
        ctx.run(run_id, step)
    body = ctx.client.post(
        f"/api/research/workflows/{run_id}/candidate-generation/dry-run", auth=AUTH
    ).json()
    assert body["wrote_candidate_events"] is False and "estimated_5m_decision_bars" in body


def test_step_model_includes_guidance(ctx: Ctx) -> None:
    run_id = _create(ctx)
    run = ctx.get(f"/api/research/workflows/{run_id}")
    dv = {s["step"]: s for s in run["steps"]}["DATA_VALIDATION"]
    assert {"purpose", "next_if_passed", "blocked_if"} <= set(dv["guidance"])


def test_evidence_preview_includes_summary(ctx: Ctx) -> None:
    run_id = _create_ready(ctx)
    ctx.run(run_id, "DATA_VALIDATION")
    body = ctx.get(
        f"/api/research/workflows/{run_id}/artifacts/historical_quality_report.json/preview"
    )
    assert body["summary"] is not None and "eligible_symbols" in body["summary"]


# --- P2F: operational readiness, next-action, Gate A artifact ----------------


def test_operational_readiness_endpoint(ctx: Ctx) -> None:
    body = ctx.get("/api/research/operational-readiness")
    assert body["overall"] in ("PASS", "WARN", "FAIL")
    names = {i["name"] for i in body["items"]}
    assert {"ml_locked", "demo_locked", "mainnet_locked", "research_only_mode"} <= names


def test_next_action_endpoint_no_run(ctx: Ctx) -> None:
    body = ctx.get("/api/research/next-action")
    assert body["action"] == "create_workflow"


def test_next_action_endpoint_after_create(ctx: Ctx) -> None:
    run_id = _create(ctx)
    body = ctx.get(f"/api/research/next-action?run_id={run_id}")
    assert body["action"] == "run_step" and body["target_step"] == "SYMBOL_DISCOVERY"


def test_delete_workflow_cancels_active_job_and_removes_run(ctx: Ctx) -> None:
    run_id = _create(ctx)
    ctx.enqueue(run_id, "SYMBOL_DISCOVERY")  # queued, active (not drained)
    r = ctx.client.delete(f"/api/research/workflows/{run_id}", auth=AUTH)
    assert r.status_code == 200 and r.json()["deleted"] is True
    # The run is gone (404) and its active job no longer blocks a fresh start.
    assert ctx.client.get(f"/api/research/workflows/{run_id}", auth=AUTH).status_code == 404
    assert ctx.research.active_job(run_id) is None


def test_delete_unknown_workflow_404(ctx: Ctx) -> None:
    assert ctx.client.delete("/api/research/workflows/nope", auth=AUTH).status_code == 404


def test_gate_a_report_artifact_listed(ctx: Ctx) -> None:
    ctx.research.context.synthetic_bars = 7300
    run_id = _create(ctx)
    for step in _IMPLEMENTED:
        ctx.run(run_id, step)
    arts = {a["name"] for a in ctx.get(f"/api/research/workflows/{run_id}/artifacts")["artifacts"]}
    assert "gate_a_report.json" in arts
    # CANDIDATE_GENERATION also emits the R-multiple trade-metrics report, served by the endpoint.
    assert "trade_metrics_report.json" in arts
    tm = ctx.get(f"/api/research/workflows/{run_id}/trade-metrics")
    assert tm["available"] is True and tm["type"] == "backtest"
    for population in ("executed", "passing"):
        assert {"overall", "by_symbol", "by_strategy", "by_side", "by_day", "by_week",
                "by_month"} <= set(tm[population])


def test_trade_metrics_unavailable_before_candidate_generation(ctx: Ctx) -> None:
    run_id = _create(ctx)
    d = ctx.get(f"/api/research/workflows/{run_id}/trade-metrics")
    assert d["available"] is False and d["reason"] == "trade_metrics_report_not_found"


def test_trade_metrics_served_from_artifact(ctx: Ctx) -> None:
    import json
    run_id = _create(ctx)
    run_dir = ctx.research.artifacts_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "executed": {"n": 2, "overall": {"n": 2, "win_rate": 0.5, "expectancy_r": 0.25}},
        "passing": {"n": 5, "overall": {"n": 5}},
    }
    (run_dir / "trade_metrics_report.json").write_text(json.dumps(payload))
    d = ctx.get(f"/api/research/workflows/{run_id}/trade-metrics")
    assert d["available"] is True and d["type"] == "backtest" and d["run_id"] == run_id
    assert d["executed"]["overall"]["expectancy_r"] == 0.25 and d["passing"]["n"] == 5


def test_trade_metrics_unknown_run_404(ctx: Ctx) -> None:
    r = ctx.client.get("/api/research/workflows/nope/trade-metrics", auth=AUTH)
    assert r.status_code == 404
