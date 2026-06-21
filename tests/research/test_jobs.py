"""Durable background job executor (P2C): enqueue/run/cancel/fail, progress, heartbeat, staleness.

These tests drive the executor inline (no worker thread) so the queue drains deterministically.
Research-only: no orders, no exchange calls, artifacts stay under ``data/research_runs/<run_id>/``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config

import crypto_trading_bot.research.executor as ex_mod
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.executor import JobActiveError, sanitize_error
from crypto_trading_bot.research.jobs import JobStatus, WorkflowJob, dump, load
from crypto_trading_bot.research.service import ResearchWorkflowService, StepBlockedError
from crypto_trading_bot.research.steps import (
    Progress,
    StepCancelledError,
    StepContext,
    StepResult,
)
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep

W = WorkflowStep
pytestmark = pytest.mark.unit


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'jobs.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, synthetic_symbols=2,
        historical_dir=tmp_path / "historical", download_universe_size=2, min_download_days=1,
        allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True
        )
    finally:
        db.dispose()


def _drain(service: ResearchWorkflowService) -> None:
    service.executor.drain()


# --- jobs domain: serialization + sanitization -------------------------------


def test_workflow_job_serialization_round_trip() -> None:
    job = WorkflowJob(
        job_id="j1", run_id="r1", step_id="DATA_VALIDATION", status=JobStatus.running,
        created_at=datetime(2024, 1, 1), progress_percent=42, progress_message="working",
        cancel_requested=True, worker_id="w", artifact_paths=["r1/a.json"],
    )
    restored = load(dump(job))
    assert restored == job
    assert restored.is_active is True


def test_sanitize_error_redacts_credentials_and_caps_length() -> None:
    msg = "boom DATABASE_URL=postgres://user:secretpw@host/db and API_KEY=abcd1234"
    clean = sanitize_error(msg)
    assert "secretpw" not in clean
    assert "abcd1234" not in clean
    assert "[REDACTED]" in clean
    assert len(sanitize_error("x" * 5000)) == 1000


# --- executor: enqueue -> run -> passed --------------------------------------


def test_enqueue_returns_queued_then_worker_runs_to_passed(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    assert job.status == JobStatus.queued and job.progress_percent == 0
    _drain(service)
    done = service.get_job(job.job_id)
    assert done is not None
    assert done.status == JobStatus.passed
    assert done.progress_percent == 100
    assert done.started_at is not None and done.finished_at is not None
    assert done.worker_id is not None


def test_workflow_state_updates_after_job_success(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    fresh = service.get(run.run_id)
    assert fresh is not None
    assert fresh.steps[W.symbol_discovery].status == StepStatus.passed
    assert "symbol_discovery" in fresh.artifacts


def test_only_one_active_job_per_run(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # queued, not drained -> active
    with pytest.raises(JobActiveError):
        service.enqueue_step(run.run_id, W.symbol_discovery)


def test_blocked_step_raises_and_creates_no_job(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    with pytest.raises(StepBlockedError, match="requires_DATA_VALIDATION_passed"):
        service.enqueue_step(run.run_id, W.universe_selection)
    assert service.list_jobs(run.run_id) == []


def test_running_a_job_does_not_auto_run_the_next(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    fresh = service.get(run.run_id)
    assert fresh is not None
    assert fresh.steps[W.symbol_selection].enabled is True
    assert fresh.steps[W.symbol_selection].status == StepStatus.not_started


# --- executor: failure handling ----------------------------------------------


def test_step_returning_error_marks_job_and_step_failed_with_sanitized_error(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_execute(step: object, run: object, ctx: object, prog: object) -> StepResult:
        return StepResult(passed=False, error="API_KEY=topsecret blew up")

    monkeypatch.setattr(ex_mod, "execute", fake_execute)
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    done = service.get_job(job.job_id)
    assert done is not None and done.status == JobStatus.failed
    assert "topsecret" not in (done.error_message or "")
    fresh = service.get(run.run_id)
    assert fresh is not None and fresh.steps[W.symbol_discovery].status == StepStatus.failed


def test_step_that_does_not_pass_is_marked_failed_not_passed(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A clean run that fails its own gate criteria (passed=False, no error) must be FAILED.
    def fake_execute(step: object, run: object, ctx: object, prog: object) -> StepResult:
        return StepResult(passed=False, summary={"reason": "no eligible symbols"})

    monkeypatch.setattr(ex_mod, "execute", fake_execute)
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    assert (service.get_job(job.job_id) or job).status == JobStatus.failed
    fresh = service.get(run.run_id)
    assert fresh is not None and fresh.steps[W.symbol_discovery].status == StepStatus.failed


def test_raised_exception_is_caught_sanitized_and_marks_failed(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_execute(step: object, run: object, ctx: object, prog: object) -> StepResult:
        raise ValueError("DATABASE_URL=postgres://u:pw@h/db boom")

    monkeypatch.setattr(ex_mod, "execute", fake_execute)
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    done = service.get_job(job.job_id)
    assert done is not None and done.status == JobStatus.failed
    assert "pw@h" not in (done.error_message or "")


# --- executor: cancellation --------------------------------------------------


def test_cancel_queued_job_marks_step_cancelled(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)  # queued, not drained
    cancelled = service.cancel_job(run.run_id, job.job_id)
    assert cancelled.status == JobStatus.cancelled
    fresh = service.get(run.run_id)
    assert fresh is not None
    assert fresh.steps[W.symbol_discovery].status == StepStatus.cancelled


def test_cancel_requested_mid_run_cancels_at_checkpoint(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)

    def fake_execute(step: object, run: object, ctx: object, prog: Progress) -> StepResult:
        prog(10, "first checkpoint")  # cancel flag still clear here
        service.executor.request_cancel_flag(job.job_id)  # cancel arrives mid-run
        prog(50, "second checkpoint")  # checkpoint observes the flag -> raises
        return StepResult(passed=True)

    monkeypatch.setattr(ex_mod, "execute", fake_execute)
    _drain(service)
    done = service.get_job(job.job_id)
    assert done is not None and done.status == JobStatus.cancelled
    fresh = service.get(run.run_id)
    assert fresh is not None
    # A cancelled step is never PASSED.
    assert fresh.steps[W.symbol_discovery].status == StepStatus.cancelled


def test_progress_checkpoint_raises_when_cancel_requested() -> None:
    flag = {"v": False}
    seen: list[int] = []
    prog = Progress(
        on_update=lambda pct, msg: seen.append(pct), on_cancel=lambda: flag["v"]
    )
    prog(10, "a")
    flag["v"] = True
    with pytest.raises(StepCancelledError):
        prog(50, "b")
    assert seen == [10, 50]


# --- progress + heartbeat ----------------------------------------------------


def test_progress_is_monotonic_and_reaches_100(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    seen: list[int] = []
    prog = Progress(on_update=lambda pct, msg: seen.append(pct))
    from crypto_trading_bot.research.steps import execute

    result = execute(W.symbol_discovery, run, service.context, prog)
    assert result.passed
    assert seen == sorted(seen)  # monotonic non-decreasing
    assert len(seen) >= 2  # multiple checkpoints -> heartbeat fires repeatedly
    assert seen[-1] == 100


def test_heartbeat_is_set_while_and_after_running(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    done = service.get_job(job.job_id)
    assert done is not None
    assert done.heartbeat_at is not None
    assert done.started_at is not None
    assert done.heartbeat_at >= done.started_at


# --- artifacts ----------------------------------------------------------------


def test_completed_job_writes_job_result_artifact(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    result_file = tmp_path / "runs" / run.run_id / "jobs" / job.job_id / "job_result.json"
    assert result_file.is_file()


def test_artifacts_stay_under_research_runs_run_dir(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    run = service.create_run()
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    run_dir = (tmp_path / "runs" / run.run_id).resolve()
    assert (run_dir / "symbol_discovery.json").is_file()
    done = service.get_job(job.job_id)
    assert done is not None
    for rel in done.artifact_paths:
        assert (run_dir.parent / rel).resolve().is_relative_to(run_dir)


# --- staleness / rerun --------------------------------------------------------


def test_param_change_marks_completed_step_stale(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)  # DATA_VALIDATION now PASSED, no active job
    service.set_params(run.run_id, universe_size=25)
    fresh = service.get(run.run_id)
    assert fresh is not None
    assert fresh.steps[W.symbol_discovery].status == StepStatus.stale


def test_param_change_cancels_active_job(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # queued, still active
    assert service.active_job(run.run_id) is not None
    service.set_params(run.run_id, universe_size=25)
    assert service.active_job(run.run_id) is None  # the in-flight job was cancelled


def test_rerun_passed_step_creates_new_job_and_marks_downstream_stale(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    service.enqueue_step(run.run_id, W.symbol_selection)
    _drain(service)
    fresh = service.get(run.run_id)
    assert fresh is not None and fresh.steps[W.symbol_selection].status == StepStatus.passed
    # Rerun the first step -> a new job, and the downstream passed step goes STALE.
    job = service.enqueue_step(run.run_id, W.symbol_discovery)
    _drain(service)
    assert len([j for j in service.list_jobs(run.run_id) if j.step_id == "SYMBOL_DISCOVERY"]) == 2
    assert service.get_job(job.job_id) is not None
    after = service.get(run.run_id)
    assert after is not None
    assert after.steps[W.symbol_selection].status == StepStatus.stale


# --- safety -------------------------------------------------------------------


def test_executor_and_jobs_do_not_import_private_bybit_client() -> None:
    import crypto_trading_bot.research.executor as ex
    import crypto_trading_bot.research.jobs as jb

    for mod in (ex, jb):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src
