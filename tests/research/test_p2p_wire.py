"""P2P-wire - CanonicalDemoRunner wired into a dashboard-driven demo session (gated, dry-run).

The shipped demo session runs the canonical pipeline (selected candidates) -> PortfolioRiskManager
-> demo adapter, double-latched by demo gates + place. Dry-run by default; demo/mainnet stay locked.
Offline only: no real orders, no network (the endpoint uses an in-memory adapter unless gated).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from starlette.testclient import TestClient
from tests.conftest import alembic_config, make_settings

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.dashboard.events import EventBus
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.canonical_pipeline import (
    build_research_manager,
    selected_candidates,
)
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


# --- shared canonical generator ---------------------------------------------


def test_selected_candidates_excludes_health_disabled_symbols() -> None:
    candles = {s: acq.synthetic_1m(s, 7300, 0.0002, _T0) for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    selected, excluded = selected_candidates(candles, disabled_symbols=["SOLUSDT"])
    assert excluded == ["SOLUSDT"]
    assert all(c.symbol != "SOLUSDT" for c in selected)  # disabled symbol never proposed


def test_selected_candidates_empty_when_nothing_in_scope() -> None:
    selected, excluded = selected_candidates({}, disabled_symbols=[])
    assert selected == [] and excluded == []


def test_build_research_manager_allows_requested_mode() -> None:
    mgr = build_research_manager(["BTCUSDT"], TradingMode.bybit_demo)
    cfg = mgr.symbols.get("BTCUSDT")
    assert cfg is not None and TradingMode.bybit_demo in cfg.allowed_trading_modes


# --- dashboard template -----------------------------------------------------


def test_dashboard_has_demo_session_button() -> None:
    html = _TEMPLATE.read_text()
    assert 'id="wf-demo-btn"' in html and "/demo-session" in html


# --- API: canonical demo session (offline, dry-run, locked) -----------------


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[tuple[TestClient, ResearchWorkflowService, Path]]:
    url = f"sqlite:///{tmp_path / 'p2pw.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")  # demo disabled by default
    runs = tmp_path / "runs"
    sctx = StepContext(artifacts_dir=runs, min_download_days=1, allow_synthetic_download=True)
    research = ResearchWorkflowService(
        db, artifacts_dir=runs, context=sctx, inline_jobs=True, required_universe_size=2,
        historical_root=tmp_path / "hist", event_sink=EventBus(),
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield TestClient(app), research, runs
    finally:
        db.dispose()


_AUTH = ("admin", "secret")


def _seed_universe(runs: Path, run_id: str, *, eligible: bool = False) -> None:
    run_dir = runs / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "universe_50_versioned.json").write_text(json.dumps({
        "universe_id": f"{run_id}:u", "symbols": ["BTCUSDT", "ETHUSDT"],
        "is_demo_live_eligible": eligible,
    }))


def test_demo_session_endpoint_is_dry_run_and_locked_by_default(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    _seed_universe(runs, run_id)
    started = client.post(
        f"/api/research/workflows/{run_id}/demo-session", auth=_AUTH
    ).json()
    assert started["started"] is True
    assert started["gates_allowed"] is False  # demo disabled by default
    assert started["place_effective"] is False and started["demo_enabled"] is False
    assert started["mainnet"] is False
    report = client.get(
        f"/api/research/workflows/{run_id}/demo-session", auth=_AUTH
    ).json()
    assert report["available"] is True
    r = report["report"]
    assert r["trading_mode"] == "bybit_demo" and r["place_effective"] is False
    assert r["result"]["placed"] == 0 and r["result"]["mainnet"] is False
    assert "demo_trading_disabled" in r["gate_blockers"]


def test_demo_session_even_with_place_query_stays_dry_run_when_locked(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    # ?place=true must NOT place when gates are blocked (demo disabled) -> place_effective False.
    client, _research, runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    _seed_universe(runs, run_id, eligible=True)  # universe eligible, but demo still disabled
    started = client.post(
        f"/api/research/workflows/{run_id}/demo-session?place=true", auth=_AUTH
    ).json()
    assert started["gates_allowed"] is False and started["place_effective"] is False


def test_demo_session_before_universe_is_not_started(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, _runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    body = client.post(
        f"/api/research/workflows/{run_id}/demo-session", auth=_AUTH
    ).json()
    assert body["started"] is False and body["reason"] == "universe_not_built_yet"
