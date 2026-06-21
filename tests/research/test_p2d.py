"""P2D workflow hardening: stale-job reaper, preflight/path validation, artifact preview, rerun.

Research-only, offline. Reaper never marks a job PASSED; previews are path-safe and byte-bounded;
workflow creation refuses arbitrary filesystem paths.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config, run_acquisition_prereqs

import crypto_trading_bot.research.executor as ex_mod
from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.jobs import JobStatus, WorkflowJob
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import StepContext, StepResult
from crypto_trading_bot.research.validation import WorkflowInputError
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep

W = WorkflowStep
pytestmark = pytest.mark.unit


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2d.db'}"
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


def _save_running_job(
    service: ResearchWorkflowService, run_id: str, *, age_s: int,
    status: JobStatus = JobStatus.running, step: str = "DATA_VALIDATION",
) -> WorkflowJob:
    job = WorkflowJob(
        job_id=new_id(), run_id=run_id, step_id=step, status=status,
        created_at=utcnow(), started_at=utcnow(), worker_id="dead-worker",
        heartbeat_at=utcnow() - timedelta(seconds=age_s), progress_percent=40,
        cancel_requested=(status == JobStatus.cancel_requested),
    )
    service.executor._save_job(job, create=True)
    return job


# --- reaper ------------------------------------------------------------------


def test_stale_running_job_older_than_threshold_becomes_stale(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    job = _save_running_job(service, run.run_id, age_s=600)
    result = service.reap_stale_jobs()
    assert job.job_id in result.reaped_job_ids
    reaped = service.get_job(job.job_id)
    assert reaped is not None and reaped.status == JobStatus.stale
    fresh = service.get(run.run_id)
    assert fresh is not None and fresh.steps[W.data_validation].status == StepStatus.stale


def test_recent_running_job_is_not_reaped(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    job = _save_running_job(service, run.run_id, age_s=10)
    result = service.reap_stale_jobs()
    assert job.job_id not in result.reaped_job_ids
    assert (service.get_job(job.job_id) or job).status == JobStatus.running


def test_stale_cancel_requested_job_is_reaped(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    job = _save_running_job(
        service, run.run_id, age_s=600, status=JobStatus.cancel_requested
    )
    service.reap_stale_jobs()
    assert (service.get_job(job.job_id) or job).status == JobStatus.stale


def test_reaper_never_marks_job_passed(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    job = _save_running_job(service, run.run_id, age_s=10_000)
    service.reap_stale_jobs()
    assert (service.get_job(job.job_id) or job).status != JobStatus.passed


def test_reap_result_and_status_report_stale_count(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    _save_running_job(service, run.run_id, age_s=600)
    result = service.reap_stale_jobs()
    assert result.to_dict()["stale_jobs_count"] == 1
    assert service.reaper_status()["last_reaper_run_at"] is not None


# --- preflight + create validation -------------------------------------------


def test_preflight_rejects_path_outside_allowed_root(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    pf = service.preflight(input_data_path=str(outside))
    check = next(c for c in pf.checks if c.name == "input_path_valid")
    assert check.passed is False and pf.passed is False


def test_preflight_rejects_missing_path(service: ResearchWorkflowService) -> None:
    pf = service.preflight(input_data_path=str(service.historical_root / "nope"))
    assert next(c for c in pf.checks if c.name == "input_path_valid").passed is False


def test_preflight_accepts_valid_historical_path(
    service: ResearchWorkflowService,
) -> None:
    data = service.historical_root / "set1"
    data.mkdir()
    (data / "BTCUSDT.csv").write_text("open_time,open,high,low,close\n")
    pf = service.preflight(
        input_data_path=str(data), start_date="2024-01-01", end_date="2024-04-01"
    )
    assert pf.passed is True


def test_create_rejects_path_outside_allowed_root(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    with pytest.raises(WorkflowInputError):
        service.create_run(input_data_path=str(tmp_path / "elsewhere"))


def test_create_rejects_non_50_universe(service: ResearchWorkflowService) -> None:
    with pytest.raises(WorkflowInputError, match="universe_size must be"):
        service.create_run(universe_size=25)


def test_create_rejects_start_not_before_end(service: ResearchWorkflowService) -> None:
    with pytest.raises(WorkflowInputError):
        service.create_run(start_date="2024-04-01", end_date="2024-04-01")


# --- artifact preview safety -------------------------------------------------


def test_preview_rejects_path_traversal(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    with pytest.raises(WorkflowInputError):
        service.artifact_preview(run.run_id, "../secret.json")


def test_preview_rejects_absolute_path(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    with pytest.raises(WorkflowInputError):
        service.artifact_preview(run.run_id, "/etc/passwd")


def test_json_artifact_preview_returns_parsed_content(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    run_acquisition_prereqs(service, run.run_id)
    service.enqueue_step(run.run_id, W.data_validation)
    service.executor.drain()
    preview = service.artifact_preview(run.run_id, "historical_quality_report.json")
    assert preview.type == "json" and preview.truncated is False
    assert isinstance(preview.content, dict) and "eligible_symbols" in preview.content


def test_csv_artifact_preview_returns_header_and_max_100_rows(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    run_dir = service.artifacts_dir / run.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lines = ["col_a,col_b"] + [f"{i},{i*2}" for i in range(500)]
    (run_dir / "rows.csv").write_text("\n".join(lines))
    preview = service.artifact_preview(run.run_id, "rows.csv")
    assert preview.type == "csv"
    assert preview.content["header"] == ["col_a", "col_b"]  # type: ignore[index]
    assert len(preview.content["rows"]) == 100 and preview.truncated is True  # type: ignore[index]


def test_preview_enforces_max_bytes_on_large_json(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    run_dir = service.artifacts_dir / run.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    big = {"items": ["x" * 1000 for _ in range(2000)]}  # > 1 MB
    (run_dir / "big.json").write_text(json.dumps(big))
    preview = service.artifact_preview(run.run_id, "big.json")
    assert preview.truncated is True
    assert "note" in preview.content  # type: ignore[operator]


# --- resumable list + resume -------------------------------------------------


def test_workflow_list_includes_active_job_status(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # queued, active (not drained)
    summary = next(r for r in service.list_run_summaries() if r["run_id"] == run.run_id)
    assert summary["active_job"] is not None
    assert summary["active_job"]["status"] == "QUEUED"  # type: ignore[index]


def test_opening_existing_run_restores_step_lock_state(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    reopened = service.get(run.run_id)  # fresh load from DB -> recompute()
    assert reopened is not None
    assert reopened.steps[W.symbol_selection].enabled is True
    assert reopened.steps[W.historical_download].enabled is False
    assert reopened.steps[W.historical_download].blocked_reason is not None


# --- rerun safety + artifact supersession ------------------------------------


def test_rerun_failed_step_creates_a_new_job(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = service.create_run()

    def boom(step: object, r: object, ctx: object, prog: object) -> StepResult:
        raise ValueError("intentional failure")

    monkeypatch.setattr(ex_mod, "execute", boom)
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    assert (service.get(run.run_id) or run).steps[W.symbol_discovery].status == StepStatus.failed
    monkeypatch.undo()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # rerun the failed step
    service.executor.drain()
    dv_jobs = [j for j in service.list_jobs(run.run_id) if j.step_id == "SYMBOL_DISCOVERY"]
    assert len(dv_jobs) == 2
    assert (service.get(run.run_id) or run).steps[W.symbol_discovery].status == StepStatus.passed


def test_failed_rerun_does_not_mark_downstream_stale(
    service: ResearchWorkflowService, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.symbol_selection)
    service.executor.drain()
    assert (service.get(run.run_id) or run).steps[W.symbol_selection].status == StepStatus.passed

    def boom(step: object, r: object, ctx: object, prog: object) -> StepResult:
        raise ValueError("rerun failed")

    monkeypatch.setattr(ex_mod, "execute", boom)
    service.enqueue_step(run.run_id, W.symbol_discovery)  # rerun, fails
    service.executor.drain()
    after = service.get(run.run_id)
    assert after is not None
    assert after.steps[W.symbol_discovery].status == StepStatus.failed
    # The previously-passed downstream step is untouched (still PASSED, not STALE).
    assert after.steps[W.symbol_selection].status == StepStatus.passed


def test_successful_rerun_marks_previous_artifact_superseded(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # rerun, succeeds
    service.executor.drain()
    recs = [
        r for r in service.artifact_records(run.run_id)
        if r["name"] == "symbol_discovery.json"
    ]
    assert len(recs) == 2
    assert sum(1 for r in recs if r["current"]) == 1
    assert sum(1 for r in recs if r["superseded"]) == 1


def test_artifact_metadata_exposes_current_and_created_by_job(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    meta = service.artifact_metadata(run.run_id, "symbol_discovery.json")
    assert meta["step_id"] == "SYMBOL_DISCOVERY"
    assert meta["created_by_job_id"] and meta["current"] is True


# --- safety ------------------------------------------------------------------


def test_p2d_modules_do_not_import_private_bybit_client() -> None:
    import crypto_trading_bot.research.reaper as reaper
    import crypto_trading_bot.research.validation as validation

    for mod in (reaper, validation):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src
