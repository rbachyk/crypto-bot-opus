"""Research workflow API: create/run/list, blocked-step 409, artifacts + gates, no auto-promote."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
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


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    url = f"sqlite:///{tmp_path / 'api.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    ctx = StepContext(artifacts_dir=tmp_path / "runs", synthetic_bars=400, synthetic_symbols=2)
    research = ResearchWorkflowService(
        db, bot_instance_id=settings.bot_instance_id, artifacts_dir=tmp_path / "runs", context=ctx
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield TestClient(app)
    finally:
        db.dispose()


def test_research_api_requires_auth(client: TestClient) -> None:
    assert client.get("/api/research/workflows").status_code == 401
    assert client.post("/api/research/workflows").status_code == 401


def test_create_workflow_starts_with_only_data_validation_enabled(client: TestClient) -> None:
    run = client.post("/api/research/workflows?universe_size=50", auth=AUTH).json()
    by_id = {s["step"]: s for s in run["steps"]}
    assert by_id["DATA_VALIDATION"]["enabled"] is True
    assert by_id["UNIVERSE_SELECTION"]["enabled"] is False
    # Future trading steps are visible but disabled with reasons (not hidden).
    assert by_id["MAINNET_GATE"]["enabled"] is False
    assert by_id["MAINNET_GATE"]["blocked_reason"]


def test_running_blocked_step_is_rejected_with_409(client: TestClient) -> None:
    run_id = client.post("/api/research/workflows", auth=AUTH).json()["run_id"]
    resp = client.post(
        f"/api/research/workflows/{run_id}/steps/UNIVERSE_SELECTION/run", auth=AUTH
    )
    assert resp.status_code == 409
    assert "requires_DATA_VALIDATION_passed" in resp.json()["detail"]


def test_run_step_does_not_auto_run_the_next(client: TestClient) -> None:
    run_id = client.post("/api/research/workflows", auth=AUTH).json()["run_id"]
    run = client.post(
        f"/api/research/workflows/{run_id}/steps/DATA_VALIDATION/run", auth=AUTH
    ).json()
    by_id = {s["step"]: s for s in run["steps"]}
    assert by_id["DATA_VALIDATION"]["status"] == "PASSED"
    assert by_id["UNIVERSE_SELECTION"]["enabled"] is True
    assert by_id["UNIVERSE_SELECTION"]["status"] == "NOT_STARTED"  # not auto-run


def test_artifacts_and_gates_endpoints(client: TestClient) -> None:
    run_id = client.post("/api/research/workflows", auth=AUTH).json()["run_id"]
    client.post(f"/api/research/workflows/{run_id}/steps/DATA_VALIDATION/run", auth=AUTH)
    arts = client.get(f"/api/research/workflows/{run_id}/artifacts", auth=AUTH).json()
    assert "historical_quality_report" in arts["artifacts"]
    gates = client.get(f"/api/research/workflows/{run_id}/gates", auth=AUTH).json()
    assert "ml_ready" in gates["summary"]


def test_ml_readiness_gate_via_api_reports_not_ready_on_tiny_fixture(client: TestClient) -> None:
    run_id = client.post("/api/research/workflows", auth=AUTH).json()["run_id"]
    for step in (
        "DATA_VALIDATION", "UNIVERSE_SELECTION", "MULTI_TIMEFRAME_BUILD", "CANDIDATE_GENERATION",
        "DATASET_EVIDENCE_GATE", "THRESHOLD_DIAGNOSTICS", "ML_READINESS_GATE",
    ):
        client.post(f"/api/research/workflows/{run_id}/steps/{step}/run", auth=AUTH)
    gates = client.get(f"/api/research/workflows/{run_id}/gates", auth=AUTH).json()
    assert gates["summary"]["ml_ready"] is False
    # ML_TRAINING stays locked.
    run = client.get(f"/api/research/workflows/{run_id}", auth=AUTH).json()
    ml = {s["step"]: s for s in run["steps"]}["ML_TRAINING"]
    assert ml["enabled"] is False and ml["blocked_reason"] == "requires_ml_ready_true"


def test_listing_returns_research_only_note(client: TestClient) -> None:
    client.post("/api/research/workflows", auth=AUTH)
    body = client.get("/api/research/workflows", auth=AUTH).json()
    assert body["workflows"] and "research-only" in body["note"]
