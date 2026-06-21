"""P2O - shadow session (theoretical order intents, no fills) + Gate C readiness.

Shadow runs the canonical pipeline and reports the selected candidates as validated order intents -
it never places orders, never simulates PnL, and never unlocks demo. Gate C aggregates shadow
signals + upstream gates (Gate B passed, emergency stop works, instance isolation). Offline only.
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
from crypto_trading_bot.dashboard.events import EVENT_TYPES, EventBus
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.gate_c import (
    SHADOW_SIGNALS_MIN,
    emergency_stop_works,
    evaluate_gate_c,
    instance_isolation_ok,
)
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.shadow_session import run_shadow_session
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event_type: str, **payload: object) -> None:
        self.events.append((event_type, payload))

    def types(self) -> list[str]:
        return [t for t, _ in self.events]


# --- shadow session ---------------------------------------------------------


def test_shadow_session_produces_intents_no_pnl_demo_locked() -> None:
    candles = {s: acq.synthetic_1m(s, 7300, 0.0002, _T0) for s in ("BTCUSDT", "ETHUSDT")}
    sink = _Sink()
    result = run_shadow_session(candles, session_id="sh1", universe_id="u1", event_sink=sink)
    assert result.trading_mode == "shadow"
    assert result.demo_enabled is False
    d = result.to_dict()
    assert "shadow_signals" in d and "valid_intents" in d and "invalid_intents" in d
    assert "realized" not in json.dumps(d) and "pnl" not in json.dumps(d).lower()  # no PnL
    assert "shadow.runner.started" in sink.types() and "shadow.runner.completed" in sink.types()
    assert all(p.get("runner_id") == "sh1" for _, p in sink.events)


def test_shadow_session_health_gating_excludes_disabled() -> None:
    candles = {s: acq.synthetic_1m(s, 7300, 0.0002, _T0) for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    result = run_shadow_session(candles, session_id="sh2", disabled_symbols=["SOLUSDT"])
    assert "SOLUSDT" in result.health_excluded_symbols
    assert result.symbols_in_scope == 2


def test_shadow_runner_event_types_registered() -> None:
    for t in ("shadow.runner.started", "shadow.runner.progress", "shadow.runner.completed",
              "shadow.runner.failed"):
        assert t in EVENT_TYPES


# --- Gate C helpers ---------------------------------------------------------


def test_emergency_stop_works_is_deterministically_true() -> None:
    assert emergency_stop_works() is True  # blocks when active, allows when clear


def test_instance_isolation_rejects_foreign_prefix() -> None:
    assert instance_isolation_ok("opus", "CBOT_OPUS") is True
    assert instance_isolation_ok("opus", "CBOT_CODEX") is False
    assert instance_isolation_ok("", "CBOT_OPUS") is False


# --- Gate C evaluator -------------------------------------------------------


def _ss(signals: int, *, invalid: int = 0) -> dict[str, object]:
    return {"session_id": f"s{signals}", "shadow_signals": signals, "invalid_intents": invalid}


def test_gate_c_passes_with_full_evidence() -> None:
    g = evaluate_gate_c(
        [_ss(60), _ss(60)], gate_b_passed=True, bot_instance_id="opus",
        order_client_id_prefix="CBOT_OPUS",
    )
    assert g.passed is True and g.blockers == []
    assert g.shadow_signals_total == 120 and g.demo_unlocked is False


def test_gate_c_blocks_below_signal_threshold() -> None:
    g = evaluate_gate_c([_ss(50)], gate_b_passed=True, bot_instance_id="opus")
    assert g.passed is False and f"shadow_signals_below_{SHADOW_SIGNALS_MIN}" in g.blockers


def test_gate_c_blocks_on_invalid_intents() -> None:
    g = evaluate_gate_c([_ss(120, invalid=4)], gate_b_passed=True, bot_instance_id="opus")
    assert "invalid_order_intents_present" in g.blockers


def test_gate_c_blocks_when_gate_b_not_passed() -> None:
    g = evaluate_gate_c([_ss(120)], gate_b_passed=False, bot_instance_id="opus")
    assert "gate_b_not_passed" in g.blockers


def test_gate_c_blocks_on_foreign_instance_prefix() -> None:
    g = evaluate_gate_c(
        [_ss(120)], gate_b_passed=True, bot_instance_id="opus",
        order_client_id_prefix="CBOT_CODEX",
    )
    assert "instance_isolation_failed" in g.blockers


def test_gate_c_never_unlocks_demo() -> None:
    g = evaluate_gate_c([_ss(500)], gate_b_passed=True, bot_instance_id="opus")
    assert g.to_dict()["demo_unlocked"] is False


# --- demo/mainnet locked + dashboard + safety -------------------------------


def test_demo_and_mainnet_remain_locked() -> None:
    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


def test_dashboard_exposes_shadow_and_gate_c() -> None:
    html = _TEMPLATE.read_text()
    assert 'id="wf-shadow-btn"' in html and "shadow-session" in html
    assert 'id="wf-gate-c"' in html and "gate-c" in html


def test_no_private_bybit_in_shadow_and_gate_c() -> None:
    import crypto_trading_bot.research.gate_c as gc
    import crypto_trading_bot.research.shadow_session as ss

    for mod in (ss, gc):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "exchange.bybit" not in src
        assert "BybitDemoExecutionClient" not in src


# --- API: aggregation over accumulated shadow sessions ----------------------


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[tuple[TestClient, ResearchWorkflowService, Path]]:
    url = f"sqlite:///{tmp_path / 'p2o.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    runs = tmp_path / "runs"
    sctx = StepContext(artifacts_dir=runs, min_download_days=1, allow_synthetic_download=True)
    research = ResearchWorkflowService(
        db, artifacts_dir=runs, context=sctx, inline_jobs=True, required_universe_size=2,
        historical_root=tmp_path / "historical", event_sink=EventBus(),
    )
    app = create_app(settings, database=db, research_service=research)
    try:
        yield TestClient(app), research, runs
    finally:
        db.dispose()


_AUTH = ("admin", "secret")


def test_gate_c_endpoint_aggregates_sessions_but_blocks_on_gate_b(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    run_dir = runs / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "shadow_sessions.json").write_text(json.dumps([_ss(60), _ss(60)]))
    g = client.get(f"/api/research/workflows/{run_id}/gate-c", auth=_AUTH).json()["gate_c"]
    assert g["shadow_signals_total"] == 120
    # No paper sessions -> Gate B not passed -> Gate C blocked (but never unlocks demo).
    assert g["passed"] is False and "gate_b_not_passed" in g["blockers"]
    assert g["demo_unlocked"] is False
    assert g["emergency_stop_works"] is True and g["instance_isolation_ok"] is True


def test_shadow_session_before_universe_is_not_started(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, _runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    body = client.post(
        f"/api/research/workflows/{run_id}/shadow-session", auth=_AUTH
    ).json()
    assert body["started"] is False and body["reason"] == "universe_not_built_yet"
