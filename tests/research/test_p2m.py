"""P2M - health-gated paper session over a frozen universe (canonical path, paper only).

The paper session runs the same canonical decision path as the research backtest but in
TradingMode.paper, excludes daily-health-disabled symbols from new entries, persists a report, and
emits paper.runner.* events. Demo/mainnet stay locked - it never places real or demo orders.
Offline only; no private Bybit calls.
"""

from __future__ import annotations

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
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.paper_session import run_paper_session
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_WARM = 7300  # > 30*4h of 1m bars so 5m/15m/1h/4h warm up
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event_type: str, **payload: object) -> None:
        self.events.append((event_type, payload))

    def types(self) -> list[str]:
        return [t for t, _ in self.events]


def _candles(symbols: list[str]) -> dict[str, list]:
    return {s: acq.synthetic_1m(s, _WARM, 0.0002, _T0) for s in symbols}


# --- paper session runner ---------------------------------------------------


def test_paper_session_runs_in_paper_mode_with_demo_locked() -> None:
    result = run_paper_session(
        _candles(["BTCUSDT", "ETHUSDT"]), session_id="s1", universe_id="u1",
    )
    assert result.trading_mode == "paper"
    assert result.demo_enabled is False  # paper only, never enables demo
    assert result.symbols_traded == 2
    assert "trading_mode" in result.to_dict() and result.to_dict()["demo_enabled"] is False


def test_paper_session_health_gating_excludes_disabled_symbols() -> None:
    result = run_paper_session(
        _candles(["BTCUSDT", "ETHUSDT", "SOLUSDT"]), session_id="s2",
        disabled_symbols=["SOLUSDT"],
    )
    assert "SOLUSDT" in result.health_excluded_symbols
    assert result.symbols_traded == 2  # SOL not traded (no new entries on disabled)
    assert result.symbols_total == 3


def test_paper_session_emits_runner_events() -> None:
    sink = _Sink()
    result = run_paper_session(
        _candles(["BTCUSDT", "ETHUSDT"]), session_id="sess-xyz", event_sink=sink,
    )
    assert "paper.runner.started" in sink.types()
    assert "paper.runner.completed" in sink.types()
    assert all(p.get("runner_id") == "sess-xyz" for _, p in sink.events)
    assert result.session_id == "sess-xyz"


def test_paper_session_with_all_symbols_disabled_is_empty_but_completes() -> None:
    sink = _Sink()
    result = run_paper_session(
        _candles(["BTCUSDT", "ETHUSDT"]), session_id="s3",
        disabled_symbols=["BTCUSDT", "ETHUSDT"], event_sink=sink,
    )
    assert result.symbols_traded == 0 and result.trade_count == 0
    assert "no_tradeable_symbols_after_health_gating" in result.warnings
    assert "paper.runner.completed" in sink.types()


# --- safety -----------------------------------------------------------------


def test_paper_session_makes_no_private_bybit_calls() -> None:
    import crypto_trading_bot.research.paper_session as mod

    src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
    assert "BybitDemoExecutionClient" not in src
    assert "BybitPrivateWebSocket" not in src
    assert "exchange.bybit" not in src


def test_demo_and_mainnet_remain_locked() -> None:
    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


# --- dashboard template -----------------------------------------------------


def test_dashboard_has_paper_session_button_paper_only() -> None:
    html = _TEMPLATE.read_text()
    assert 'id="wf-paper-btn"' in html and "paper-session" in html
    assert "paper.runner." in html  # the SSE handler routes paper runner events


# --- API: launch + read (offline) -------------------------------------------


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[tuple[TestClient, ResearchWorkflowService]]:
    url = f"sqlite:///{tmp_path / 'p2m.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    hist = tmp_path / "historical"
    hist.mkdir()
    sctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=_WARM, synthetic_symbols=3,
        historical_dir=hist, download_universe_size=3, min_download_days=1,
        allow_synthetic_download=True,
    )
    research = ResearchWorkflowService(
        db, bot_instance_id=settings.bot_instance_id, artifacts_dir=tmp_path / "runs",
        context=sctx, inline_jobs=True, required_universe_size=3, historical_root=hist,
        event_sink=EventBus(),
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield TestClient(app), research
    finally:
        db.dispose()


_AUTH = ("admin", "secret")


def test_paper_session_before_universe_is_not_started(
    ctx: tuple[TestClient, ResearchWorkflowService],
) -> None:
    client, _research = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    body = client.post(
        f"/api/research/workflows/{run_id}/paper-session", auth=_AUTH
    ).json()
    assert body["started"] is False and body["reason"] == "universe_not_built_yet"


# Runs the full 6-step chain + a paper session (~18s); the logic is unit-covered above.
@pytest.mark.slow
def test_paper_session_runs_and_persists_report_offline(
    ctx: tuple[TestClient, ResearchWorkflowService],
) -> None:
    client, research = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    research.set_params(run_id, start_date="2024-01-01", end_date="2024-02-20")
    for step in ("SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD",
                 "DOWNLOAD_VALIDATION", "DATA_VALIDATION", "UNIVERSE_SELECTION"):
        client.post(f"/api/research/workflows/{run_id}/steps/{step}/run", auth=_AUTH)
        research.executor.drain()
    started = client.post(
        f"/api/research/workflows/{run_id}/paper-session", auth=_AUTH
    ).json()
    assert started["started"] is True and started["demo_enabled"] is False
    report = client.get(
        f"/api/research/workflows/{run_id}/paper-session", auth=_AUTH
    ).json()
    assert report["available"] is True
    r = report["report"]
    assert r["trading_mode"] == "paper" and r["demo_enabled"] is False
    assert r["symbols_traded"] == 3
