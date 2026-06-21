"""P2E real-historical-data readiness: discovery, coverage, Gate A, dry-run, guidance, worker.

Offline only - no live Bybit calls. Discovery samples files; Gate A is pre-ML evidence; ML stays
locked. Fixtures write tiny CSVs under an allowed historical root.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config, run_acquisition_prereqs

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research.gate_a import evaluate_gate_a
from crypto_trading_bot.research.service import ResearchWorkflowService, StepBlockedError
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep, new_run

W = WorkflowStep
pytestmark = pytest.mark.unit


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2e.db'}"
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


def _write_csv(
    root: Path, symbol: str, *, rows: int = 4,
    first: str = "2024-01-01T00:00:00+00:00", last: str = "2024-06-01T00:00:00+00:00",
) -> None:
    lines = ["timestamp,open,high,low,close,volume", f"{first},1,1,1,1,5"]
    lines += ["2024-03-01T00:00:00+00:00,1,1,1,1,5" for _ in range(max(0, rows - 2))]
    lines.append(f"{last},1,1,1,1,5")
    (root / f"{symbol}.csv").write_text("\n".join(lines))


# --- discovery ---------------------------------------------------------------


def test_discovery_lists_valid_csv_files(service: ResearchWorkflowService) -> None:
    _write_csv(service.historical_root, "BTCUSDT")
    _write_csv(service.historical_root, "ETHUSDT")
    disc = service.discover_historical()
    assert disc["files_found"] == 2 and disc["valid_symbol_files"] == 2
    assert set(disc["symbols_found"]) == {"BTCUSDT", "ETHUSDT"}
    assert disc["detected_timeframes"] == ["1m"]


def test_discovery_reports_invalid_filename(service: ResearchWorkflowService) -> None:
    _write_csv(service.historical_root, "BTCUSDT")
    (service.historical_root / "bad name.csv").write_text("timestamp,open\n1,2\n")
    disc = service.discover_historical()
    reasons = {f["initial_validation_reason"] for f in disc["invalid_files"]}
    assert "unrecognized_filename" in reasons


def test_discovery_samples_large_file_without_full_load(service: ResearchWorkflowService) -> None:
    _write_csv(service.historical_root, "BIGUSDT", rows=2000)
    disc = service.discover_historical()
    sym = next(s for s in disc["per_symbol_summary"] if s["symbol"] == "BIGUSDT")
    assert sym["rows_sampled"] <= 5  # only a handful of rows were read
    assert sym["estimated_total_rows"] > 100  # but the total is estimated from size


# --- coverage ----------------------------------------------------------------


def test_coverage_reports_eligible_estimate(service: ResearchWorkflowService) -> None:
    for i in range(3):
        _write_csv(service.historical_root, f"SYM{i}USDT")
    cov = service.coverage_historical(start="2024-02-01", end="2024-05-01")
    assert cov["eligible_symbols_estimate"] == 3
    assert cov["date_range_days"] == 90


def test_coverage_blocks_universe_50_when_too_few(service: ResearchWorkflowService) -> None:
    for i in range(10):
        _write_csv(service.historical_root, f"SYM{i}USDT")
    cov = service.coverage_historical(start="2024-02-01", end="2024-05-01")
    assert cov["can_build_universe_50"] is False
    assert any("need_50" in b for b in cov["blockers"])


def test_coverage_allows_universe_50_when_enough(service: ResearchWorkflowService) -> None:
    for i in range(50):
        _write_csv(service.historical_root, f"SYM{i:02d}USDT")
    cov = service.coverage_historical(start="2024-02-01", end="2024-05-01")
    assert cov["eligible_symbols_estimate"] == 50
    assert cov["can_build_universe_50"] is True


# --- workflow creation for historical_csv ------------------------------------


def test_create_historical_csv_records_input_path(service: ResearchWorkflowService) -> None:
    _write_csv(service.historical_root, "BTCUSDT")
    run = service.create_run(
        input_data_path=str(service.historical_root),
        start_date="2024-01-01", end_date="2024-06-01",
    )
    assert run.input_data_path == str(service.historical_root)
    assert run.universe_size == service.required_universe_size


def test_preflight_gates_creation_when_no_csv_found(service: ResearchWorkflowService) -> None:
    empty = service.historical_root / "empty"
    empty.mkdir()
    pf = service.preflight(input_data_path=str(empty))
    assert pf.passed is False
    assert next(c for c in pf.checks if c.name == "csv_files_found").passed is False


# --- Gate A ------------------------------------------------------------------


_GATE_A_PASSING = {
    "historical_data_quality_passed": True,
    "eligible_symbols": 55,
    "selected_universe_size": 50,
    "date_range_days": 120,
    "total_candidates": 4000,
    "executed_selected_candidates": 500,
    "candidates_with_outcome_labels": 450,
    "label_leakage_check_passed": True,
    "timeframe_data_quality_passed": True,
}


def test_gate_a_passes_when_all_criteria_met() -> None:
    result = evaluate_gate_a(_GATE_A_PASSING)
    assert result.passed is True and result.blockers == []


def test_gate_a_fails_with_explicit_blockers_on_low_labels() -> None:
    values = {**_GATE_A_PASSING, "candidates_with_outcome_labels": 10}
    result = evaluate_gate_a(values)
    assert result.passed is False
    assert "candidates_with_outcome_labels" in result.blockers


def test_gate_a_service_reads_run_gate_results(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    # Inject passing evidence directly to exercise the service-level evaluation.
    fetched = service.get(run.run_id)
    assert fetched is not None
    fetched.gate_results.update(_GATE_A_PASSING)
    service._persist(fetched)
    assert service.gate_a(run.run_id)["gate_a_passed"] is True


def test_ml_training_stays_locked_without_ml_ready_even_if_gate_a_evidence_present() -> None:
    run = new_run("r1", __import__("datetime").datetime.now(__import__("datetime").UTC))
    for step in (
        W.data_validation, W.universe_selection, W.multi_timeframe_build, W.candidate_generation,
        W.dataset_evidence_gate, W.threshold_diagnostics, W.ml_readiness_gate,
    ):
        run.steps[step].status = StepStatus.passed
        run.steps[step].params_hash = run.params_hash()
    run.gate_results.update(_GATE_A_PASSING)  # Gate A evidence present...
    run.gate_results["gate_a_passed"] = True  # ...Gate A passes...
    run.gate_results["ml_ready"] = False      # ...but readiness says not ready
    from crypto_trading_bot.research.workflow import recompute

    recompute(run)
    assert run.steps[W.ml_training].enabled is False
    assert run.steps[W.ml_training].blocked_reason == "requires_ml_ready_true"


# --- step guidance -----------------------------------------------------------


def test_step_model_exposes_guidance_text() -> None:
    run = new_run("r1", __import__("datetime").datetime.now(__import__("datetime").UTC))
    d = run.steps[W.data_validation].to_dict()
    assert {"purpose", "next_if_passed", "blocked_if"} <= set(d["guidance"])  # type: ignore[arg-type]
    assert "CSV" in d["guidance"]["purpose"]  # type: ignore[index]


# --- worker status -----------------------------------------------------------


def test_worker_status_reports_active_and_stale_info(service: ResearchWorkflowService) -> None:
    status = service.worker_status()
    assert status["worker_required_for_long_steps"] is True
    assert {"active_worker_detected", "stale_jobs_count", "last_job_heartbeat"} <= set(status)


def test_worker_status_warns_when_jobs_queued_but_no_worker(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)  # QUEUED, inline -> no worker thread
    status = service.worker_status()
    assert status["active_worker_detected"] is False
    assert status["warning"] is not None and "worker" in status["warning"].lower()


# --- dry-run -----------------------------------------------------------------


def _run_until_multi_timeframe(service: ResearchWorkflowService) -> str:
    service.context.synthetic_bars = 7300  # warm 5m/15m/1h/4h for the multi-timeframe gate
    run = service.create_run()
    run_acquisition_prereqs(service, run.run_id)
    for step in (W.data_validation, W.universe_selection, W.multi_timeframe_build):
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
    return run.run_id


def test_dry_run_estimates_cycles_without_writing_candidate_events(
    service: ResearchWorkflowService,
) -> None:
    run_id = _run_until_multi_timeframe(service)
    estimate = service.dry_run_candidate_generation(run_id)
    assert estimate["wrote_candidate_events"] is False
    assert estimate["estimated_5m_decision_bars"] >= 0
    assert "expected_runtime_category" in estimate
    assert not (service.artifacts_dir / run_id / "candidate_events.csv").exists()


def test_dry_run_blocked_before_multi_timeframe_passed(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    with pytest.raises(StepBlockedError, match="requires_MULTI_TIMEFRAME_BUILD_passed"):
        service.dry_run_candidate_generation(run.run_id)


# --- evidence preview --------------------------------------------------------


def test_evidence_preview_returns_key_summary_fields(service: ResearchWorkflowService) -> None:
    run = service.create_run()
    run_acquisition_prereqs(service, run.run_id)
    service.enqueue_step(run.run_id, W.data_validation)
    service.executor.drain()
    preview = service.artifact_preview(run.run_id, "historical_quality_report.json")
    assert preview.summary is not None and "eligible_symbols" in preview.summary


def test_evidence_preview_still_rejects_traversal(service: ResearchWorkflowService) -> None:
    from crypto_trading_bot.research.validation import WorkflowInputError

    run = service.create_run()
    with pytest.raises(WorkflowInputError):
        service.artifact_preview(run.run_id, "../escape.json")


# --- safety ------------------------------------------------------------------


def test_p2e_modules_do_not_import_private_bybit_client() -> None:
    import crypto_trading_bot.research.gate_a as gate_a
    import crypto_trading_bot.research.historical as historical

    for mod in (gate_a, historical):
        src = Path(mod.__file__).read_text()  # type: ignore[arg-type]
        assert "BybitDemoExecutionClient" not in src
        assert "BybitPrivateWebSocket" not in src
        assert "exchange.bybit" not in src
