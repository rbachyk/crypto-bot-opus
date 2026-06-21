"""P2F real-data run operations: runbook, ops supervisor, readiness, Gate A artifact, guidance.

Offline only - no live Bybit calls. The ops supervisor only polls the DB and reaps; Gate A is
persisted as a standalone artifact; ML stays locked.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from scripts.run_research_ops import main as ops_main
from scripts.run_research_ops import run_ops_once, supervise
from tests.conftest import alembic_config, run_acquisition_prereqs

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext, _runtime_category
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep, new_run, recompute

W = WorkflowStep
pytestmark = pytest.mark.unit
_IMPLEMENTED = [
    W.symbol_discovery, W.symbol_selection, W.historical_download, W.download_validation,
    W.data_validation, W.universe_selection, W.multi_timeframe_build, W.candidate_generation,
    W.dataset_evidence_gate, W.threshold_diagnostics, W.ml_readiness_gate,
]


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2f.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    hist = tmp_path / "historical"
    hist.mkdir()
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=tmp_path / "historical", download_universe_size=2, min_download_days=1,
        allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True,
            required_universe_size=2,
            historical_root=hist, stale_after_seconds=300,
        )
    finally:
        db.dispose()


# --- runbook -----------------------------------------------------------------


def test_runbook_exists_and_mentions_dashboard_sequence() -> None:
    runbook = Path("docs/research_workflow_runbook.md")
    assert runbook.is_file()
    text = runbook.read_text()
    assert "Exact dashboard sequence" in text
    assert "data/historical" in text
    assert "Gate A" in text


# --- ops supervisor ----------------------------------------------------------


def test_ops_help_works() -> None:
    with pytest.raises(SystemExit) as exc:
        ops_main(["--help"])
    assert exc.value.code == 0


def test_run_ops_once_runs_without_exchange_calls(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # one QUEUED job to drain
    result = run_ops_once(service)
    assert result["worker_jobs_processed"] == 1
    assert result["reaped_stale_jobs"] == 0
    fresh = service.get(run.run_id)
    assert fresh is not None and fresh.steps[W.symbol_discovery].status == StepStatus.passed


def test_ops_supervisor_runs_reaper_on_interval(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    reaps = {"n": 0}
    real_reap = service.reap_stale_jobs

    def counting_reap(**kwargs: object):  # type: ignore[no-untyped-def]
        reaps["n"] += 1
        return real_reap()

    monkeypatch.setattr(service, "reap_stale_jobs", counting_reap)
    stop = threading.Event()
    ticks = {"n": 0}

    def fake_sleep(_seconds: float) -> None:
        ticks["n"] += 1
        if ticks["n"] >= 2:
            stop.set()

    clock = iter([0.0, 100.0, 200.0, 300.0])  # advance past the 60s reaper interval each cycle
    supervise(
        service, reaper_interval_seconds=60, worker_poll_interval_seconds=2,
        stop_event=stop, sleep=fake_sleep, clock=lambda: next(clock),
    )
    assert reaps["n"] >= 1  # reaper fired on the configured interval


def test_ops_supervisor_shuts_down_when_stop_set(service: ResearchWorkflowService) -> None:
    stop = threading.Event()
    stop.set()  # already stopped -> loop body never runs, returns immediately
    supervise(
        service, reaper_interval_seconds=60, worker_poll_interval_seconds=2,
        stop_event=stop, sleep=lambda s: None,
    )  # must return without hanging


# --- operational readiness ---------------------------------------------------


def test_readiness_returns_pass_warn_fail_items(service: ResearchWorkflowService) -> None:
    r = service.operational_readiness()
    assert r["overall"] in ("PASS", "WARN", "FAIL")
    names = {i["name"] for i in r["items"]}
    assert {"historical_data_folder_exists", "ml_locked", "demo_locked", "mainnet_locked"} <= names
    for item in r["items"]:
        assert item["status"] in ("PASS", "WARN", "FAIL")


def test_readiness_warns_with_download_path_when_historical_folder_missing(
    service: ResearchWorkflowService,
) -> None:
    service.historical_root.rmdir()  # remove the folder
    r = service.operational_readiness()
    folder = next(i for i in r["items"] if i["name"] == "historical_data_folder_exists")
    # P2H: a missing folder is a WARN with a path forward (download steps), never a dead-end FAIL.
    assert folder["status"] == "WARN"
    assert "Historical Download" in folder["message"]


def test_readiness_warns_when_fewer_than_50_symbols(service: ResearchWorkflowService) -> None:
    (service.historical_root / "BTCUSDT.csv").write_text(
        "timestamp,open,high,low,close,volume\n2024-01-01T00:00:00+00:00,1,1,1,1,5\n"
    )
    r = service.operational_readiness()
    can = next(i for i in r["items"] if i["name"] == "can_build_universe_50")
    assert can["status"] == "WARN"


def test_readiness_passes_universe_when_enough_symbols(service: ResearchWorkflowService) -> None:
    for i in range(50):
        (service.historical_root / f"SYM{i:02d}USDT.csv").write_text(
            "timestamp,open,high,low,close,volume\n2024-01-01T00:00:00+00:00,1,1,1,1,5\n"
        )
    r = service.operational_readiness()
    can = next(i for i in r["items"] if i["name"] == "can_build_universe_50")
    assert can["status"] == "PASS"


# --- Gate A artifact ---------------------------------------------------------


def test_gate_a_report_persisted_as_standalone_artifact(service: ResearchWorkflowService) -> None:
    service.context.synthetic_bars = 7300  # warm the full chain through candidate generation
    run = service.create_run(start_date="2024-01-01", end_date="2024-02-20")
    for step in _IMPLEMENTED:
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
    path = service.artifacts_dir / run.run_id / "gate_a_report.json"
    assert path.is_file()
    records = {r["name"] for r in service.artifact_records(run.run_id)}
    assert "gate_a_report.json" in records


def test_gate_a_report_contains_all_required_fields(service: ResearchWorkflowService) -> None:
    service.context.synthetic_bars = 7300
    run = service.create_run(start_date="2024-01-01", end_date="2024-02-20")
    for step in _IMPLEMENTED:
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
    preview = service.artifact_preview(run.run_id, "gate_a_report.json")
    content = preview.content
    assert isinstance(content, dict)
    required = {
        "gate_a_passed", "gate_a_blockers", "historical_data_quality_passed", "eligible_symbols",
        "selected_universe_size", "date_range_days", "total_candidates",
        "executed_selected_candidates", "candidates_with_outcome_labels",
        "label_leakage_check_passed", "timeframe_data_quality_passed", "created_at",
        "source_artifacts",
    }
    assert required <= set(content)


# --- ML lock -----------------------------------------------------------------


def _all_implemented_passed(run, *, gate_a_passed: bool, ml_ready: bool):  # type: ignore[no-untyped-def]
    for step in _IMPLEMENTED:
        run.steps[step].status = StepStatus.passed
        run.steps[step].params_hash = run.params_hash()
    run.gate_results["gate_a_passed"] = gate_a_passed
    run.gate_results["ml_ready"] = ml_ready
    recompute(run)
    return run


def test_ml_training_locked_when_gate_a_fails() -> None:
    run = _all_implemented_passed(
        new_run("r", datetime.now(UTC)), gate_a_passed=False, ml_ready=False
    )
    assert run.steps[W.ml_training].enabled is False


def test_ml_training_locked_when_gate_a_passes_but_ml_not_ready() -> None:
    run = _all_implemented_passed(
        new_run("r", datetime.now(UTC)), gate_a_passed=True, ml_ready=False
    )
    assert run.steps[W.ml_training].enabled is False
    assert run.steps[W.ml_training].blocked_reason == "requires_ml_ready_true"


# --- next-action guidance ----------------------------------------------------


def test_next_action_create_workflow_when_no_run(service: ResearchWorkflowService) -> None:
    assert service.next_action(None)["action"] == "create_workflow"


def test_next_action_run_symbol_discovery_after_create(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    a = service.next_action(run.run_id)
    # P2H: the first action is now Symbol Discovery, not Data Validation.
    assert a["action"] == "run_step" and a["target_step"] == "SYMBOL_DISCOVERY"


def test_next_action_inspect_artifact_after_validation_failure(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    import crypto_trading_bot.research.executor as ex_mod
    from crypto_trading_bot.research.steps import StepResult

    monkeypatch.setattr(
        ex_mod, "execute",
        lambda *a, **k: StepResult(passed=False, summary={"reason": "bad data"}),
    )
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    a = service.next_action(run.run_id)
    assert a["action"] == "inspect_artifact"
    assert "symbol_discovery.json" in str(a["detail"])


def test_next_action_ml_locked_when_readiness_fails(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    fetched = service.get(run.run_id)
    assert fetched is not None
    for step in _IMPLEMENTED:
        fetched.steps[step].status = StepStatus.passed
        fetched.steps[step].params_hash = fetched.params_hash()
    fetched.gate_results["gate_a_passed"] = True
    fetched.gate_results["ml_ready"] = False
    service._persist(fetched)
    a = service.next_action(run.run_id)
    assert a["action"] == "ml_locked"


# --- dry-run categories ------------------------------------------------------


def test_dry_run_report_includes_complexity_and_categories(
    service: ResearchWorkflowService,
) -> None:
    service.context.synthetic_bars = 7300
    run = service.create_run()
    run_acquisition_prereqs(service, run.run_id)
    for step in (W.data_validation, W.universe_selection, W.multi_timeframe_build):
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
    est = service.dry_run_candidate_generation(run.run_id)
    for key in (
        "estimated_candidate_generation_complexity", "expected_runtime_category",
        "estimated_artifact_size_category", "risk_of_timeout_or_large_run", "recommended_action",
    ):
        assert key in est


def test_very_large_runtime_category_for_50_symbols_over_90_days() -> None:
    assert _runtime_category(50, 120) == "very_large"
    assert _runtime_category(40, 60) == "large"
    assert _runtime_category(5, 3) == "small"


# --- safety ------------------------------------------------------------------


def test_p2f_modules_do_not_import_private_bybit_client() -> None:
    from scripts import run_research_ops

    import crypto_trading_bot.research.ops as ops_mod

    for mod in (ops_mod, run_research_ops):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src
