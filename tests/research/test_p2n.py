"""P2N - paper session accumulation + Gate B (paper -> shadow) readiness.

Paper sessions accumulate toward the >= 100-trade Gate B threshold; evaluate_gate_b aggregates them
(+ reuses the candidate dataset report for score-bucket ordering) and reports readiness WITHOUT
unlocking shadow/demo. Offline only; no private Bybit calls.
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
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.gate_b import PAPER_TRADES_MIN, evaluate_gate_b
from crypto_trading_bot.research.paper_session import run_paper_session
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS, WorkflowStep

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")


def _session(trades: int, *, dups: int = 0, no_trade: int = 5) -> dict[str, object]:
    return {
        "session_id": f"s{trades}", "trade_count": trades, "duplicate_decisions": dups,
        "no_trade_decisions": no_trade, "candidates_recorded": trades + no_trade,
    }


_ORDERED_DATASET = {
    "score_bucket_outcome_metrics": {
        "0.0-0.2": {"avg_outcome_R": -0.3}, "0.8-1.0": {"avg_outcome_R": 0.4},
    }
}
_UNORDERED_DATASET = {
    "score_bucket_outcome_metrics": {
        "0.0-0.2": {"avg_outcome_R": 0.5}, "0.8-1.0": {"avg_outcome_R": -0.2},
    }
}


# --- gate_b evaluator -------------------------------------------------------


def test_gate_b_passes_with_sufficient_evidence() -> None:
    g = evaluate_gate_b(
        [_session(60), _session(60)], candidate_dataset_report=_ORDERED_DATASET
    )
    assert g.passed is True and g.blockers == []
    assert g.paper_trades_total == 120 and g.shadow_unlocked is False


def test_gate_b_fails_below_100_paper_trades() -> None:
    g = evaluate_gate_b([_session(40)], candidate_dataset_report=_ORDERED_DATASET)
    assert g.passed is False
    assert f"paper_trades_below_{PAPER_TRADES_MIN}" in g.blockers


def test_gate_b_fails_on_duplicate_decisions() -> None:
    g = evaluate_gate_b(
        [_session(120, dups=3)], candidate_dataset_report=_ORDERED_DATASET
    )
    assert "duplicate_decisions_present" in g.blockers


def test_gate_b_fails_when_no_trade_decisions_not_logged() -> None:
    g = evaluate_gate_b(
        [_session(120, no_trade=0)], candidate_dataset_report=_ORDERED_DATASET
    )
    assert "no_trade_decisions_not_logged" in g.blockers


def test_gate_b_bucket_ordering_unavailable_without_dataset() -> None:
    g = evaluate_gate_b([_session(120)], candidate_dataset_report=None)
    assert "score_bucket_ordering_unavailable" in g.blockers
    assert g.score_buckets_ordered is None


def test_gate_b_detects_unordered_buckets() -> None:
    g = evaluate_gate_b([_session(120)], candidate_dataset_report=_UNORDERED_DATASET)
    assert g.score_buckets_ordered is False
    assert "score_buckets_not_ordered" in g.blockers


def test_gate_b_never_unlocks_shadow_even_when_ready() -> None:
    g = evaluate_gate_b([_session(200)], candidate_dataset_report=_ORDERED_DATASET)
    assert g.passed is True and g.shadow_unlocked is False
    assert g.to_dict()["shadow_unlocked"] is False


def test_no_paper_sessions_blocks_gate_b() -> None:
    g = evaluate_gate_b([], candidate_dataset_report=_ORDERED_DATASET)
    assert g.passed is False and "no_paper_sessions_recorded" in g.blockers


# --- paper session captures Gate B signals ----------------------------------


def test_paper_session_captures_gate_b_signals() -> None:
    candles = {s: acq.synthetic_1m(s, 7300, 0.0002, _T0) for s in ("BTCUSDT", "ETHUSDT")}
    result = run_paper_session(candles, session_id="sig1")
    d = result.to_dict()
    assert "candidates_recorded" in d and "duplicate_decisions" in d and "no_trade_decisions" in d
    assert result.duplicate_decisions == 0  # canonical loop proposes each decision once


# --- demo/shadow stay locked ------------------------------------------------


def test_demo_and_mainnet_remain_locked() -> None:
    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS


# --- dashboard --------------------------------------------------------------


def test_dashboard_exposes_gate_b() -> None:
    html = _TEMPLATE.read_text()
    assert 'id="wf-gate-b"' in html and "gate-b" in html


# --- API: aggregation over accumulated sessions -----------------------------


@pytest.fixture()
def ctx(tmp_path: Path) -> Iterator[tuple[TestClient, ResearchWorkflowService, Path]]:
    url = f"sqlite:///{tmp_path / 'p2n.db'}"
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


def test_gate_b_endpoint_aggregates_accumulated_sessions(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    run_dir = runs / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "paper_sessions.json").write_text(json.dumps([_session(60), _session(60)]))
    (run_dir / "candidate_dataset_report.json").write_text(json.dumps(_ORDERED_DATASET))
    body = client.get(f"/api/research/workflows/{run_id}/gate-b", auth=_AUTH).json()
    g = body["gate_b"]
    assert g["passed"] is True and g["paper_trades_total"] == 120
    assert g["shadow_unlocked"] is False


def test_gate_b_endpoint_not_ready_without_sessions(
    ctx: tuple[TestClient, ResearchWorkflowService, Path],
) -> None:
    client, _research, _runs = ctx
    run_id = client.post("/api/research/workflows", auth=_AUTH).json()["run_id"]
    g = client.get(f"/api/research/workflows/{run_id}/gate-b", auth=_AUTH).json()["gate_b"]
    assert g["passed"] is False and "no_paper_sessions_recorded" in g["blockers"]


def test_no_private_bybit_in_gate_b() -> None:
    import crypto_trading_bot.research.gate_b as mod

    src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
    assert "exchange.bybit" not in src and "BybitDemoExecutionClient" not in src
