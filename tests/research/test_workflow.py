"""Research workflow: dependency locking, step execution, artifacts, staleness, no auto-promote."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.service import ResearchWorkflowService, StepBlockedError
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import (
    IMPLEMENTED_STEPS,
    StepStatus,
    WorkflowStep,
    new_run,
    recompute,
)

W = WorkflowStep
pytestmark = pytest.mark.unit
_ACQUISITION = [
    W.symbol_discovery, W.symbol_selection, W.historical_download, W.download_validation,
]
_IMPLEMENTED_ORDER = [
    *_ACQUISITION,
    W.data_validation, W.universe_selection, W.multi_timeframe_build, W.candidate_generation,
    W.dataset_evidence_gate, W.threshold_diagnostics, W.ml_readiness_gate,
]


def _run_acquisition(service: ResearchWorkflowService, run_id: str) -> None:
    """Synchronously run the four acquisition steps so DATA_VALIDATION becomes enabled (P2H)."""
    service.set_params(run_id, start_date="2024-01-01", end_date="2024-02-20")  # 30+ day range
    for step in _ACQUISITION:
        service.run_step(run_id, step)


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'wf.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=tmp_path / "historical", download_universe_size=2, min_download_days=1,
        allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, required_universe_size=2,
        )
    finally:
        db.dispose()


# --- domain: locking ---------------------------------------------------------


def test_new_workflow_starts_with_only_symbol_discovery_enabled() -> None:
    run = new_run("r1", datetime.now(UTC))
    assert run.steps[W.symbol_discovery].enabled is True
    assert run.steps[W.symbol_discovery].status == StepStatus.not_started
    # DATA_VALIDATION is now gated behind the acquisition steps (P2H).
    assert run.steps[W.data_validation].enabled is False
    assert run.steps[W.data_validation].blocked_reason == "requires_DOWNLOAD_VALIDATION_passed"
    for step in WorkflowStep:
        if step != W.symbol_discovery:
            assert run.steps[step].enabled is False
            assert run.steps[step].status == StepStatus.blocked


def test_universe_selection_blocked_until_data_validation_passed() -> None:
    run = new_run("r1", datetime.now(UTC))
    assert run.steps[W.universe_selection].blocked_reason == "requires_DATA_VALIDATION_passed"
    run.steps[W.data_validation].status = StepStatus.passed
    run.steps[W.data_validation].params_hash = run.params_hash()
    recompute(run)
    assert run.steps[W.universe_selection].enabled is True


def test_future_trading_steps_are_visible_but_disabled_with_reasons() -> None:
    run = new_run("r1", datetime.now(UTC))
    s = run.to_dict()["steps"]
    by_id = {x["step"]: x for x in s}
    assert by_id["ML_TRAINING"]["enabled"] is False
    assert by_id["ML_TRAINING"]["blocked_reason"] == "requires_ML_READINESS_GATE_passed"
    assert by_id["BACKTEST_GATE"]["blocked_reason"] == "requires_ML_TRAINING_passed"
    assert by_id["MAINNET_GATE"]["blocked_reason"] == "requires_DEMO_GATE_passed"
    # All twelve steps are present (visible), none hidden.
    assert len(s) == len(list(WorkflowStep))


def test_ml_training_enabled_only_when_readiness_passed_and_ml_ready_true() -> None:
    run = new_run("r1", datetime.now(UTC))
    for step in _IMPLEMENTED_ORDER:
        run.steps[step].status = StepStatus.passed
        run.steps[step].params_hash = run.params_hash()
    run.gate_results["gate_a_passed"] = True  # Gate A evidence is in; ML readiness still governs.
    recompute(run)
    # Gate ran but the dataset is NOT ready -> ML training stays locked.
    assert run.steps[W.ml_training].enabled is False
    assert run.steps[W.ml_training].blocked_reason == "requires_ml_ready_true"
    # Now the readiness gate reports ready -> ML training unlocks (still must be clicked).
    run.gate_results["ml_ready"] = True
    recompute(run)
    assert run.steps[W.ml_training].enabled is True


def test_mainnet_gate_requires_demo_passed_and_manual_approval() -> None:
    run = new_run("r1", datetime.now(UTC))
    for step in WorkflowStep:
        if step != W.mainnet_gate:
            run.steps[step].status = StepStatus.passed
            run.steps[step].params_hash = run.params_hash()
    run.gate_results["ml_ready"] = True
    recompute(run, manual_approval=False)
    assert run.steps[W.mainnet_gate].blocked_reason == "requires_manual_approval"
    recompute(run, manual_approval=True)
    assert run.steps[W.mainnet_gate].enabled is True


def test_step_model_exposes_enabled_status_blocked_reason_action_label() -> None:
    d = new_run("r1", datetime.now(UTC)).steps[W.data_validation].to_dict()
    assert {"enabled", "status", "blocked_reason", "action_label", "implemented"} <= set(d)


# --- service: execution, artifacts, locking ----------------------------------


def test_step_run_fails_when_dependency_is_missing(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    with pytest.raises(StepBlockedError, match="requires_DATA_VALIDATION_passed"):
        service.run_step(run.run_id, W.universe_selection)


def test_data_validation_creates_quality_artifact(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    _run_acquisition(service, run.run_id)
    run = service.run_step(run.run_id, W.data_validation)
    assert run.steps[W.data_validation].status == StepStatus.passed
    assert "historical_quality_report" in run.artifacts


def test_universe_and_candidate_and_readiness_artifacts(service: ResearchWorkflowService) -> None:
    service.context.synthetic_bars = 7300  # enough 1m to warm 5m/15m/1h/4h for the full chain
    run = service.create_run(start_date="2024-01-01", end_date="2024-02-20")
    for step in _IMPLEMENTED_ORDER:
        run = service.run_step(run.run_id, step)
        assert run.steps[step].status == StepStatus.passed
    assert "universe_50" in run.artifacts
    assert "candidate_events" in run.artifacts
    assert "ml_readiness_report" in run.artifacts
    assert "candidate_dataset_report" in run.artifacts


def test_artifacts_written_under_research_runs_run_id(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    run = service.create_run()
    _run_acquisition(service, run.run_id)
    service.run_step(run.run_id, W.data_validation)
    run_dir = tmp_path / "runs" / run.run_id
    assert (run_dir / "historical_quality_report.json").is_file()


def test_running_a_step_never_auto_runs_the_next(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    _run_acquisition(service, run.run_id)
    run = service.run_step(run.run_id, W.data_validation)
    # DATA_VALIDATION passed and UNIVERSE_SELECTION is now enabled - but NOT executed.
    assert run.steps[W.data_validation].status == StepStatus.passed
    assert run.steps[W.universe_selection].enabled is True
    assert run.steps[W.universe_selection].status == StepStatus.not_started


def test_ml_training_disabled_when_ml_ready_false(service: ResearchWorkflowService) -> None:
    service.context.synthetic_bars = 7300
    run = service.create_run(start_date="2024-01-01", end_date="2024-02-20")
    for step in _IMPLEMENTED_ORDER:
        run = service.run_step(run.run_id, step)
    assert run.gate_results["ml_ready"] is False  # tiny synthetic fixture is not ready
    assert run.steps[W.ml_training].enabled is False
    # On the tiny synthetic fixture Gate A also fails, so that is the first reported blocker.
    with pytest.raises(StepBlockedError, match="requires_gate_a_passed"):
        service.run_step(run.run_id, W.ml_training)


def test_artifact_marked_stale_when_input_params_change(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    _run_acquisition(service, run.run_id)
    run = service.run_step(run.run_id, W.data_validation)
    assert run.steps[W.data_validation].status == StepStatus.passed
    run = service.set_params(run.run_id, universe_size=25)
    assert run.steps[W.data_validation].status == StepStatus.stale


def test_implemented_steps_are_acquisition_through_backtest_gate() -> None:
    # The 11-step chain runs in order; ML_TRAINING (R6) and BACKTEST_GATE (Gate A) are also
    # implemented but separately gated (ml_ready + gate_a; ml_training), so they are not in the
    # linear order - they are recommended in their own order in the verdict block.
    assert len(_IMPLEMENTED_ORDER) == 11
    deferred = {W.ml_training, W.backtest_gate}
    assert frozenset(_IMPLEMENTED_ORDER) | deferred == IMPLEMENTED_STEPS
    assert deferred <= IMPLEMENTED_STEPS and len(IMPLEMENTED_STEPS) == 13


# --- safety: no live exchange client, CLI fallback still works ----------------


def test_research_workflow_does_not_import_private_bybit_client() -> None:
    import crypto_trading_bot.research.service as svc
    import crypto_trading_bot.research.steps as steps
    import crypto_trading_bot.research.workflow as wf

    for mod in (wf, steps, svc):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src


def test_existing_p2a_cli_still_runs_as_fallback(tmp_path: Path) -> None:
    from scripts.run_candidate_dataset import main

    rc = main([
        "--bars", "300", "--symbols", "2",
        "--output", str(tmp_path / "ev.csv"), "--report", str(tmp_path / "rep.json"),
    ])
    assert rc == 0 and (tmp_path / "ev.csv").exists()
