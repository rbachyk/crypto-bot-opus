"""Research workflow service: create runs, execute dependency-locked steps, persist state (P2B).

This is the canonical control surface behind the dashboard/API. It enforces the dependency graph (a
blocked step cannot be run), executes only the implemented steps, persists the workflow state to the
DB, and - critically - **never auto-promotes**: running one step does not start the next. The
offline CLIs remain a manual fallback; this service is how research is meant to be driven.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from crypto_trading_bot.data.historical_csv import load_directory
from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.repositories import ResearchWorkflowRunRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.execution.canonical_demo_runner import CanonicalDemoRunner
from crypto_trading_bot.execution.demo_execution_adapter import DemoExecutionAdapter
from crypto_trading_bot.execution.demo_gates import DemoGateResult
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research import historical as hist
from crypto_trading_bot.research import ops
from crypto_trading_bot.research import workflow as wf
from crypto_trading_bot.research.canonical_pipeline import (
    load_regime_confidence_scorer,
    load_signal_quality_scorer,
    selected_candidates,
)
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.research.executor import JobActiveError, ResearchJobExecutor
from crypto_trading_bot.research.gate_a import evaluate_gate_a
from crypto_trading_bot.research.gate_b import evaluate_gate_b
from crypto_trading_bot.research.gate_c import evaluate_gate_c
from crypto_trading_bot.research.health_feed import (
    TurnoverProvider,
    build_health_inputs,
    fetch_live_signals,
)
from crypto_trading_bot.research.jobs import WorkflowJob
from crypto_trading_bot.research.paper_session import run_paper_session
from crypto_trading_bot.research.reaper import (
    DEFAULT_STALE_AFTER_SECONDS,
    ReapResult,
    ResearchReaper,
)
from crypto_trading_bot.research.shadow_session import run_shadow_session
from crypto_trading_bot.research.steps import (
    StepContext,
    StepResult,
    build_research_manager,
    dry_run_candidate_generation,
    effective_historical_data_path,
    execute,
)
from crypto_trading_bot.research.universe_health import evaluate_universe_health
from crypto_trading_bot.research.validation import (
    DEFAULT_HISTORICAL_ROOT,
    ArtifactPreview,
    PreflightResult,
    build_preview,
    preflight_checks,
    safe_artifact_path,
    validate_create,
)
from crypto_trading_bot.research.workflow import StepStatus, WorkflowRun, WorkflowStep
from crypto_trading_bot.risk.models import AccountState

DEFAULT_ARTIFACTS_DIR = Path("data/research_runs")


def _env_bool(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, *, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _coerce_int(value: object) -> int:
    return int(value) if isinstance(value, int | float | str) else 0


def _disabled_symbols(health: dict[str, object]) -> set[str]:
    """The set of symbols a health report marks disabled-for-new-entries (P2M gating)."""
    if not health.get("available"):
        return set()
    report = health.get("health")
    if not isinstance(report, dict):
        return set()
    disabled = report.get("disabled_for_new_entries")
    return {str(s) for s in disabled} if isinstance(disabled, list) else set()


def _span_days(earliest: object, latest: object) -> int | None:
    """Whole days spanned by two ISO timestamps (for the readiness range check)."""
    from datetime import datetime

    if not isinstance(earliest, str) or not isinstance(latest, str):
        return None
    try:
        return (datetime.fromisoformat(latest) - datetime.fromisoformat(earliest)).days
    except ValueError:
        return None


class StepBlockedError(Exception):
    """Raised when a caller tries to run a step whose dependencies are not satisfied."""

    def __init__(self, step: WorkflowStep, reason: str) -> None:
        self.step = step
        self.reason = reason
        super().__init__(f"{step.value} is blocked: {reason}")


class ResearchWorkflowService:
    """Create + drive research workflow runs. Pure orchestration; no live trading."""

    def __init__(
        self,
        database: Database,
        *,
        bot_instance_id: str = "opus",
        artifacts_dir: Path = DEFAULT_ARTIFACTS_DIR,
        context: StepContext | None = None,
        inline_jobs: bool = False,
        historical_root: Path = DEFAULT_HISTORICAL_ROOT,
        stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
        required_universe_size: int = 50,
        event_sink: EventSink | None = None,
    ) -> None:
        self.database = database
        self.instance = bot_instance_id
        self.artifacts_dir = artifacts_dir
        self.historical_root = historical_root
        self.events = event_sink
        # P2M: paper sessions run inline (synchronous) when true, else in a daemon thread.
        self.inline_jobs = inline_jobs
        # Serialises the read-modify-write of the paper/shadow session accumulators so two
        # concurrent session threads for the same run can't drop a record (audit P2P).
        self._session_append_lock = threading.Lock()
        # Production = 50 (the hard universe gate). Tests pass a small value to exercise the full
        # chain cheaply; strict 50-symbol behaviour is proven by a dedicated universe_size=50 run.
        self.required_universe_size = required_universe_size
        self.context = context or StepContext(
            artifacts_dir=artifacts_dir,
            # Off by default: rotating the universe changes the downloaded symbol set, forcing a
            # fresh long-history download. Intended for demo/live later; opt in with
            # UNIVERSE_ROTATION_ENABLED=true. Research/backtest runs keep a stable frozen universe.
            universe_rotation_enabled=_env_bool("UNIVERSE_ROTATION_ENABLED", default=False),
            # CANDIDATE_GENERATION streams the replay in time chunks of this many days; lower it
            # (e.g. CANDIDATE_CHUNK_DAYS=90) on a memory-tight host to shrink the peak working set.
            candidate_chunk_days=_env_int("CANDIDATE_CHUNK_DAYS", default=180),
        )
        # P2H: downloads land in the historical root; the public client is created lazily on demand.
        if self.context.historical_dir is None:
            self.context.historical_dir = historical_root
        # Wire the real public Bybit client only for real runs. When synthetic downloads are
        # allowed (offline tests/dev) we leave the factory unset so the offline path is used and
        # the suite never touches the live network; a fake client may still be injected explicitly.
        if (
            self.context.market_client_factory is None
            and not self.context.allow_synthetic_download
        ):
            self.context.market_client_factory = acq.default_market_client
        self.executor = ResearchJobExecutor(
            database, self, context=self.context, bot_instance_id=bot_instance_id,
            inline=inline_jobs, event_sink=event_sink,
        )
        self.reaper = ResearchReaper(
            database, self, bot_instance_id=bot_instance_id,
            stale_after_seconds=stale_after_seconds,
        )

    # ------------------------------------------------------------- persistence
    def _persist(self, run: WorkflowRun, *, create: bool = False) -> None:
        with self.database.session() as session:
            repo = ResearchWorkflowRunRepository(session)
            payload = wf.dump(run)
            if create:
                repo.create(
                    bot_instance_id=self.instance, run_id=run.run_id, status=run.status.value,
                    current_step=run.current_step, input_data_path=run.input_data_path,
                    updated_at=run.updated_at, state=payload,
                )
                return
            row = repo.by_run_id(run.run_id, bot_instance_id=self.instance)
            if row is not None:
                repo.update(
                    row, status=run.status.value, current_step=run.current_step,
                    input_data_path=run.input_data_path, updated_at=run.updated_at, state=payload,
                )

    def get(self, run_id: str) -> WorkflowRun | None:
        with self.database.session() as session:
            row = ResearchWorkflowRunRepository(session).by_run_id(
                run_id, bot_instance_id=self.instance
            )
            return wf.load(dict(row.state)) if row is not None else None

    def delete_run(self, run_id: str) -> None:
        """Cancel any active job and permanently delete the run, its jobs, and its artifacts (P2J).

        Lets the operator stop a stuck/abandoned workflow and start fresh from the dashboard.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        active = self.executor.active_job(run_id)
        if active is not None:
            self.executor.cancel(run_id, active.job_id)
        from crypto_trading_bot.db.repositories import ResearchWorkflowJobRepository

        with self.database.session() as session:
            job_repo = ResearchWorkflowJobRepository(session)
            for job in job_repo.for_run(bot_instance_id=self.instance, run_id=run_id):
                session.delete(job)
            row = ResearchWorkflowRunRepository(session).by_run_id(
                run_id, bot_instance_id=self.instance
            )
            if row is not None:
                session.delete(row)
        shutil.rmtree(self.artifacts_dir / run_id, ignore_errors=True)
        self._emit("workflow.updated", run_id=run_id, status="deleted")

    def delete_job(self, run_id: str, job_id: str) -> None:
        """Delete a finished job row (P2K control contract). Active jobs must be cancelled first."""
        from crypto_trading_bot.db.repositories import ResearchWorkflowJobRepository

        job = self.executor.get_job(job_id)
        if job is None or job.run_id != run_id:
            raise KeyError(job_id)
        if job.is_active:
            raise JobActiveError("cannot delete an active job; cancel it first")
        with self.database.session() as session:
            repo = ResearchWorkflowJobRepository(session)
            row = repo.by_job_id(job_id, bot_instance_id=self.instance)
            if row is not None:
                session.delete(row)
        self._emit(
            "job.deleted", run_id=run_id, job_id=job_id, step_id=job.step_id, status="DELETED",
        )

    def list_runs(self, *, limit: int = 100) -> list[WorkflowRun]:
        with self.database.session() as session:
            rows = ResearchWorkflowRunRepository(session).recent(
                bot_instance_id=self.instance, limit=limit
            )
            return [wf.load(dict(r.state)) for r in rows]

    # --------------------------------------------------------------- commands
    def create_run(
        self,
        *,
        input_data_path: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        universe_size: int | None = None,
    ) -> WorkflowRun:
        """Create a run after validating inputs (no arbitrary paths; fixed universe size).

        ``data/historical`` need not exist yet - the acquisition workflow downloads into it.
        """
        size = universe_size if universe_size is not None else self.required_universe_size
        validate_create(
            input_data_path=input_data_path, start_date=start_date, end_date=end_date,
            universe_size=size, allowed_root=self.historical_root,
            required_universe_size=self.required_universe_size,
        )
        run = wf.new_run(
            new_id(), utcnow(), input_data_path=input_data_path, start_date=start_date,
            end_date=end_date, universe_size=size,
        )
        self._persist(run, create=True)
        self._emit("workflow.created", run_id=run.run_id, status="created")
        return run

    def _emit(self, event_type: str, **payload: object) -> None:
        """Publish a workflow-level event (no-op without an event sink)."""
        if self.events is not None:
            self.events.emit(event_type, **payload)

    def preflight(
        self,
        *,
        input_data_path: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        universe_size: int = 50,
    ) -> PreflightResult:
        """Readiness checks shown in the dashboard before a run is created/started."""
        return preflight_checks(
            input_data_path=input_data_path, start_date=start_date, end_date=end_date,
            universe_size=universe_size, allowed_root=self.historical_root,
            artifacts_dir=self.artifacts_dir,
        )

    def run_step(self, run_id: str, step: WorkflowStep) -> WorkflowRun:
        """Run one step **synchronously** (CLI/fallback + tests). Never auto-promotes.

        The dashboard/API drives steps through :meth:`enqueue_step` (background jobs); this is the
        synchronous equivalent, sharing :meth:`apply_result` so the state transitions are identical.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        reason = wf.blocked_reason(step, run)
        if reason is not None:
            raise StepBlockedError(step, reason)
        if step not in wf.IMPLEMENTED_STEPS:
            raise StepBlockedError(step, "step_not_implemented_in_this_phase")
        result = execute(step, run, self.context)
        status = StepStatus.passed if result.passed else StepStatus.failed
        return self.apply_result(run_id, step, result, status)

    def apply_result(
        self,
        run_id: str,
        step: WorkflowStep,
        result: StepResult,
        status: StepStatus,
        *,
        job_id: str | None = None,
    ) -> WorkflowRun:
        """Write a step's result into the workflow state and recompute locks (no auto-promotion).

        A successful (re)run marks any downstream step that had passed as STALE - its evidence now
        predates fresh artifacts and must be re-run - and supersedes the previous artifact records
        for this step (P2D), recording which job produced the new ones.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        now = utcnow()
        state = run.steps[step]
        state.last_run_at = now
        state.summary = result.summary
        state.artifacts = list(result.artifacts.values())
        state.params_hash = run.params_hash()
        state.status = status
        if status == StepStatus.passed:
            run.artifacts.update(
                {name: f"{run.run_id}/{fname}" for name, fname in result.artifacts.items()}
            )
            wf.record_artifacts(
                run, step, result.artifacts, job_id=job_id, created_at=now.isoformat()
            )
            run.gate_results.update(result.gate_results)
            if (
                step in (WorkflowStep.symbol_selection, WorkflowStep.universe_selection)
                and result.selected_symbols
            ):
                run.selected_symbols = result.selected_symbols
            wf.mark_downstream_stale(run, step)
        run.error_message = result.error
        run.current_step = step.value
        run.updated_at = utcnow()
        run.status = status
        wf.recompute(run)
        self._persist(run)
        return run

    # ----------------------------------------------------------- background jobs
    def enqueue_step(self, run_id: str, step: WorkflowStep) -> WorkflowJob:
        """Queue a step for background execution; return its job immediately (no auto-promote)."""
        return self.executor.enqueue(run_id, step)

    def cancel_job(self, run_id: str, job_id: str) -> WorkflowJob:
        return self.executor.cancel(run_id, job_id)

    def list_jobs(self, run_id: str) -> list[WorkflowJob]:
        return self.executor.list_jobs(run_id)

    def get_job(self, job_id: str) -> WorkflowJob | None:
        return self.executor.get_job(job_id)

    def active_job(self, run_id: str) -> WorkflowJob | None:
        return self.executor.active_job(run_id)

    # --------------------------------------------------------------- reaper (P2D)
    def reap_stale_jobs(self, *, stale_after_seconds: int | None = None) -> ReapResult:
        return self.reaper.reap(stale_after_seconds=stale_after_seconds)

    def reaper_status(self) -> dict[str, object]:
        return self.reaper.status()

    # -------------------------------------------------- historical data (P2E)
    def discover_historical(self) -> dict[str, object]:
        """Fast sampled discovery of CSVs under the allowed historical root."""
        return hist.discover(self.historical_root)

    def coverage_historical(
        self, *, start: str | None, end: str | None
    ) -> dict[str, object]:
        """Date-range coverage preview: can a 50-symbol universe be built for [start, end]?"""
        return hist.coverage(self.historical_root, start=start, end=end)

    # --------------------------------------------------------- Gate A (P2E)
    def gate_a(self, run_id: str) -> dict[str, object]:
        """Evaluate Gate A (pre-ML data/candidate evidence) from this run's accumulated evidence."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return evaluate_gate_a(run.gate_results).to_dict()

    def trade_metrics(self, run_id: str) -> dict[str, object]:
        """The backtest R-multiple trade-metrics report (CANDIDATE_GENERATION artifact).

        These are backtest-only metrics (the candidate-generation run is in backtest mode); they
        never mix with the live/paper/demo closed-trade analytics (which come from the DB and are
        scoped by ``trading_mode``). Returns ``available=False`` with a reason when the run has not
        produced the artifact yet (e.g. CANDIDATE_GENERATION not run).
        """
        if self.get(run_id) is None:
            raise KeyError(run_id)
        path = safe_artifact_path(self.artifacts_dir, run_id, "trade_metrics_report.json")
        if not path.is_file():
            return {
                "available": False,
                "run_id": run_id,
                "reason": "trade_metrics_report_not_found",
                "note": "Run CANDIDATE_GENERATION to produce backtest trade metrics for this run.",
            }
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "available": False, "run_id": run_id,
                "reason": f"read_error: {type(exc).__name__}",
            }
        return {"available": True, "run_id": run_id, "type": "backtest", **data}

    # ------------------------------------------------- worker status (P2E)
    def worker_status(self) -> dict[str, object]:
        """Operational visibility: is a background worker alive, are jobs heartbeating?"""
        last_hb: str | None = None
        with self.database.session() as session:
            from crypto_trading_bot.db.repositories import ResearchWorkflowJobRepository

            repo = ResearchWorkflowJobRepository(session)
            running = repo.running_or_cancel_requested(bot_instance_id=self.instance)
            queued = repo.queued(bot_instance_id=self.instance)
        heartbeats = [j.heartbeat_at for j in running if j.heartbeat_at is not None]
        cutoff = utcnow() - timedelta(seconds=self.reaper.stale_after_seconds)
        fresh = [hb for hb in heartbeats if hb >= cutoff]
        if heartbeats:
            last_hb = max(heartbeats).isoformat()
        thread_alive = self.executor.worker_alive()
        active_worker = bool(fresh) or thread_alive
        warn = (not active_worker) and bool(queued)
        return {
            "worker_required_for_long_steps": True,
            "active_worker_detected": active_worker,
            "in_process_worker_thread_alive": thread_alive,
            "queued_jobs": len(queued),
            "running_jobs": len(running),
            "last_job_heartbeat": last_hb,
            "stale_jobs_count": self.executor.count_stale(),
            "last_reaper_run_at": self.reaper.status()["last_reaper_run_at"],
            "warning": (
                "Background worker may not be running. Long steps will remain queued "
                "until a worker is active." if warn else None
            ),
        }

    # ------------------------------------------ operational readiness (P2F)
    def operational_readiness(self) -> dict[str, object]:
        """PASS/WARN/FAIL checklist the operator must satisfy before a real run (P2F §4)."""
        items: list[dict[str, object]] = []

        def add(name: str, status: str, message: str) -> None:
            items.append({"name": name, "status": status, "message": message})

        root = self.historical_root
        folder_ok = root.is_dir()
        # P2H: acquisition steps download the data, so a missing folder is a WARN with a path
        # forward, never a dead-end FAIL.
        # P2K: the dashboard is event-driven (no polling). Report whether the event bus is wired.
        add(
            "event_stream", "PASS" if self.events is not None else "WARN",
            "SSE event bus wired (server-pushed updates; no polling)" if self.events is not None
            else "no event sink wired; dashboard updates unavailable",
        )
        add("symbol_discovery_available", "PASS", "public symbol discovery available (fallback ok)")
        add(
            "historical_download_available", "PASS",
            "dashboard downloader available (public market data only)",
        )
        latest = self.list_runs(limit=1)
        run0 = latest[0] if latest else None
        sel_ok = run0 is not None and "selected_symbols_50" in run0.artifacts
        add(
            "selected_symbols_50_exists", "PASS" if sel_ok else "WARN",
            "50 symbols selected" if sel_ok else "run Symbol Discovery -> Symbol Selection",
        )
        dlv_ok = bool(run0 and run0.gate_results.get("download_validation_passed"))
        add(
            "download_validation_passed", "PASS" if dlv_ok else "WARN",
            "download validated" if dlv_ok else "run Historical Download -> Download Validation",
        )
        add(
            "historical_data_folder_exists", "PASS" if folder_ok else "WARN",
            f"{root} exists" if folder_ok
            else "Historical data not downloaded yet. Run Symbol Discovery -> Symbol Selection -> "
            "Historical Download.",
        )
        disc = hist.discover(root)
        csv_count = _coerce_int(disc["files_found"])
        valid = _coerce_int(disc["valid_symbol_files"])
        add(
            "historical_csv_files_count", "PASS" if csv_count > 0 else "WARN",
            f"{csv_count} csv file(s), {valid} valid",
        )
        add(
            "eligible_symbols_estimate", "PASS" if valid >= 50 else "WARN",
            f"~{valid} eligible symbol file(s)",
        )
        add(
            "can_build_universe_50", "PASS" if valid >= 50 else "WARN",
            "enough symbols for a 50-universe" if valid >= 50 else "need >= 50 valid symbol files",
        )
        span = _span_days(disc.get("earliest_timestamp"), disc.get("latest_timestamp"))
        add(
            "recommended_range_days_met",
            "PASS" if span is not None and span >= 60 else "WARN",
            f"~{span} day(s) of data found" if span is not None else "no dated CSVs yet"
            " (recommend >= 60 days)",
        )
        w = self.worker_status()
        add(
            "worker_status", "PASS" if w["active_worker_detected"] else "WARN",
            "background worker active" if w["active_worker_detected"]
            else "no active worker detected - start scripts/run_research_ops.py",
        )
        reaper = self.reaper.status()
        add(
            "reaper_status", "PASS" if reaper["last_reaper_run_at"] else "WARN",
            f"last reap {reaper['last_reaper_run_at']}" if reaper["last_reaper_run_at"]
            else "reaper has not run yet",
        )
        stale = _coerce_int(reaper["stale_jobs_count"])
        add(
            "stale_jobs_count", "PASS" if stale == 0 else "WARN",
            f"{stale} stale job(s)" if stale else "no stale jobs",
        )
        from crypto_trading_bot.research.validation import _is_writable

        writable = _is_writable(self.artifacts_dir)
        add(
            "artifact_directory_writable", "PASS" if writable else "FAIL",
            f"{self.artifacts_dir} writable" if writable else f"{self.artifacts_dir} not writable",
        )
        add("research_only_mode", "PASS", "research-only - no demo/mainnet, no live calls")
        add("ml_locked", "PASS", "ML training locked until Gate A + ml_ready")
        add("demo_locked", "PASS", "demo trading locked")
        add("mainnet_locked", "PASS", "mainnet trading locked")
        worst = "FAIL" if any(i["status"] == "FAIL" for i in items) else (
            "WARN" if any(i["status"] == "WARN" for i in items) else "PASS"
        )
        return {"overall": worst, "items": items}

    # ----------------------------------------------- next-action guidance (P2F)
    def next_action(self, run_id: str | None = None) -> dict[str, object]:
        """The single recommended next action for the operator (or 'create a workflow')."""
        run = self.get(run_id) if run_id else None
        active = self.executor.active_job(run_id) if run_id else None
        gate_a_passed = bool(run.gate_results.get("gate_a_passed")) if run else False
        ml_ready = bool(run.gate_results.get("ml_ready")) if run else False
        return dict(
            ops.recommended_next_action(
                run, gate_a_passed=gate_a_passed, ml_ready=ml_ready,
                active_job_step=active.step_id if active else None,
            )
        )

    # ------------------------------------------- dry-run candidate gen (P2E)
    def dry_run_candidate_generation(self, run_id: str) -> dict[str, object]:
        """Estimate candidate-generation workload (requires MULTI_TIMEFRAME_BUILD passed)."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.steps[WorkflowStep.multi_timeframe_build].status != StepStatus.passed:
            raise StepBlockedError(
                WorkflowStep.candidate_generation, "requires_MULTI_TIMEFRAME_BUILD_passed"
            )
        return dry_run_candidate_generation(run, self.context)

    # ------------------------------------------------------ artifacts/preview (P2D)
    def artifact_records(self, run_id: str) -> list[dict[str, object]]:
        """Artifact records (current + superseded) with on-disk size, for the dashboard."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        items: list[dict[str, object]] = []
        for rec in run.artifact_records:
            d = rec.to_dict()
            path = self.artifacts_dir / run_id / rec.name
            d["type"] = rec.name.rsplit(".", 1)[-1] if "." in rec.name else "file"
            d["size_bytes"] = path.stat().st_size if path.is_file() else None
            items.append(d)
        return items

    def artifact_metadata(self, run_id: str, name: str) -> dict[str, object]:
        """Safe metadata for one artifact (path-validated; never exposes the absolute path)."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        path = safe_artifact_path(self.artifacts_dir, run_id, name)
        if not path.is_file():
            raise FileNotFoundError(name)
        rec = next((r for r in run.artifact_records if r.name == name and r.current), None)
        if rec is None:
            rec = next((r for r in run.artifact_records if r.name == name), None)
        return {
            "name": name,
            "type": name.rsplit(".", 1)[-1] if "." in name else "file",
            "relative_path": f"{run_id}/{name}",
            "size_bytes": path.stat().st_size,
            "step_id": rec.step_id if rec else None,
            "created_by_job_id": rec.created_by_job_id if rec else None,
            "current": rec.current if rec else None,
            "superseded": rec.superseded if rec else None,
        }

    def artifact_preview(self, run_id: str, name: str) -> ArtifactPreview:
        """Bounded, path-safe preview of an artifact (JSON summary / CSV head / text)."""
        if self.get(run_id) is None:
            raise KeyError(run_id)
        path = safe_artifact_path(self.artifacts_dir, run_id, name)
        if not path.is_file():
            raise FileNotFoundError(name)
        return build_preview(path, name)

    def universe_panel(self, run_id: str) -> dict[str, object]:
        """Universe panel for the dashboard (P2K §10): versioned universe + gate + daily health.

        Reads the frozen ``universe_50_versioned.json`` (built by UNIVERSE_SELECTION) and reports
        per-symbol health WITHOUT re-selecting. Health here uses the frozen baseline only (no live
        feed in research), so symbols read healthy until a live signal says otherwise.
        """
        if self.get(run_id) is None:
            raise KeyError(run_id)
        versioned = self._read_artifact_json(run_id, "universe_50_versioned.json")
        gate = self._read_artifact_json(run_id, "universe_gate_report.json")
        if versioned is None:
            return {"run_id": run_id, "available": False, "reason": "universe_not_built_yet"}
        raw_symbols = versioned.get("symbols")
        symbols = [str(s) for s in raw_symbols] if isinstance(raw_symbols, list) else []
        health = evaluate_universe_health(
            universe_id=str(versioned.get("universe_id", run_id)), symbols=symbols, inputs=[],
        )
        return {
            "run_id": run_id, "available": True,
            "universe": versioned, "gate": gate, "health": health.to_dict(),
        }

    def universe_health_check(self, run_id: str) -> dict[str, object]:
        """Run the daily health check against LIVE public signals (P2L) - never re-selects.

        Best-effort: fetches public 24h quote volume for the frozen universe and marks degraded/
        disabled symbols. Offline or without a public client it falls back to baseline (healthy).
        Read-only public data; no orders, no private access.
        """
        if self.get(run_id) is None:
            raise KeyError(run_id)
        versioned = self._read_artifact_json(run_id, "universe_50_versioned.json")
        if versioned is None:
            return {"run_id": run_id, "available": False, "reason": "universe_not_built_yet"}
        raw_symbols = versioned.get("symbols")
        symbols = [str(s) for s in raw_symbols] if isinstance(raw_symbols, list) else []
        raw_base = versioned.get("liquidity_baselines")
        baselines = {
            str(k): float(v) for k, v in raw_base.items()
        } if isinstance(raw_base, dict) else {}
        signals = fetch_live_signals(symbols, self._turnover_provider())
        inputs = build_health_inputs(symbols, baselines, signals)
        report = evaluate_universe_health(
            universe_id=str(versioned.get("universe_id", run_id)), symbols=symbols, inputs=inputs,
        )
        return {
            "run_id": run_id, "available": True, "live_data": signals.has_live_data,
            "universe_id": str(versioned.get("universe_id", run_id)),
            "health": report.to_dict(),
        }

    def _turnover_provider(self) -> TurnoverProvider:
        """Public 24h-turnover fetch from the market client, or an empty provider when offline."""
        factory = self.context.market_client_factory
        client = factory() if factory else None
        fetch = getattr(client, "fetch_turnover_24h", None)
        if callable(fetch):
            return fetch
        return dict

    def start_paper_session(
        self, run_id: str, *, starting_equity: Decimal = Decimal("100")
    ) -> dict[str, object]:
        """Launch a health-gated paper session over the frozen universe (P2M). Paper only.

        Runs the canonical decision path in TradingMode.paper, excluding daily-health-disabled
        symbols from new entries, and persists ``paper_session_report.json``. Threaded in prod
        (progress/completion arrive over SSE paper.runner.* events); synchronous inline in tests.
        Demo/mainnet stay locked - this never places real or demo orders.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        versioned = self._read_artifact_json(run_id, "universe_50_versioned.json")
        if versioned is None:
            return {"run_id": run_id, "started": False, "reason": "universe_not_built_yet"}
        raw_symbols = versioned.get("symbols")
        symbols = [str(s) for s in raw_symbols] if isinstance(raw_symbols, list) else []
        health = self.universe_health_check(run_id)
        disabled = _disabled_symbols(health)
        data_dir = effective_historical_data_path(run, self.context)
        candles = (
            {s: r.candles for s, r in load_directory(data_dir, symbols).items() if r.candles}
            if data_dir is not None else {}
        )
        session_id = new_id()
        universe_id = str(versioned.get("universe_id", run_id))

        scorer = self._signal_quality_scorer(run_id)
        regime_scorer = self._regime_confidence_scorer(run_id)

        def _work() -> None:
            try:
                result = run_paper_session(
                    candles, session_id=session_id, universe_id=universe_id,
                    disabled_symbols=sorted(disabled), starting_equity=starting_equity,
                    event_sink=self.events, ml_scorer=scorer,
                    regime_confidence_scorer=regime_scorer,
                )
                self._write_artifact_json(run_id, "paper_session_report.json", result.to_dict())
                self._append_paper_session(run_id, result.to_dict())  # P2N: accumulate for Gate B
            except Exception as exc:  # surface, never crash the worker thread
                self._emit("paper.runner.failed", runner_id=session_id, status="failed",
                           summary={"error": str(exc)[:200]})

        if self.inline_jobs:
            _work()
        else:
            threading.Thread(
                target=_work, name=f"paper-session-{session_id}", daemon=True
            ).start()
        return {
            "run_id": run_id, "started": True, "session_id": session_id,
            "universe_id": universe_id, "tradeable_symbols": len(candles) - len(disabled),
            "health_excluded": sorted(disabled), "demo_enabled": False,
        }

    def paper_session_report(self, run_id: str) -> dict[str, object]:
        """The latest persisted paper session summary (P2M), or available=False if none yet."""
        if self.get(run_id) is None:
            raise KeyError(run_id)
        report = self._read_artifact_json(run_id, "paper_session_report.json")
        if report is None:
            return {"run_id": run_id, "available": False}
        return {"run_id": run_id, "available": True, "report": report}

    def gate_b(self, run_id: str) -> dict[str, object]:
        """Gate B (paper -> shadow) readiness over accumulated paper sessions (P2N).

        Reuses the run's candidate dataset report for the score-bucket ordering check. Never unlocks
        shadow/demo - the shadow step stays locked; this is evidence for a human reviewer.
        """
        if self.get(run_id) is None:
            raise KeyError(run_id)
        sessions = self._paper_sessions(run_id)
        dataset = self._read_artifact_json(run_id, "candidate_dataset_report.json")
        result = evaluate_gate_b(sessions, candidate_dataset_report=dataset)
        return {"run_id": run_id, "gate_b": result.to_dict()}

    def start_shadow_session(self, run_id: str) -> dict[str, object]:
        """Launch a health-gated shadow session (theoretical order intents only) over the universe.

        Shadow places no orders and simulates no PnL (P2O). Threaded in prod / inline in tests;
        accumulates into shadow_sessions.json. Demo/mainnet stay locked. Warns (does not block) when
        Gate B is not yet passed - shadow evidence may still be generated for review.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        versioned = self._read_artifact_json(run_id, "universe_50_versioned.json")
        if versioned is None:
            return {"run_id": run_id, "started": False, "reason": "universe_not_built_yet"}
        raw_symbols = versioned.get("symbols")
        symbols = [str(s) for s in raw_symbols] if isinstance(raw_symbols, list) else []
        disabled = _disabled_symbols(self.universe_health_check(run_id))
        data_dir = effective_historical_data_path(run, self.context)
        candles = (
            {s: r.candles for s, r in load_directory(data_dir, symbols).items() if r.candles}
            if data_dir is not None else {}
        )
        session_id = new_id()
        universe_id = str(versioned.get("universe_id", run_id))
        gate_b_passed = self._gate_b_passed(run_id)
        scorer = self._signal_quality_scorer(run_id)
        regime_scorer = self._regime_confidence_scorer(run_id)

        def _work() -> None:
            try:
                result = run_shadow_session(
                    candles, session_id=session_id, universe_id=universe_id,
                    disabled_symbols=sorted(disabled), event_sink=self.events, ml_scorer=scorer,
                    regime_confidence_scorer=regime_scorer,
                )
                self._write_artifact_json(run_id, "shadow_session_report.json", result.to_dict())
                self._append_shadow_session(run_id, result.to_dict())
            except Exception as exc:
                self._emit("shadow.runner.failed", runner_id=session_id, status="failed",
                           summary={"error": str(exc)[:200]})

        if self.inline_jobs:
            _work()
        else:
            threading.Thread(
                target=_work, name=f"shadow-session-{session_id}", daemon=True
            ).start()
        return {
            "run_id": run_id, "started": True, "session_id": session_id,
            "universe_id": universe_id, "gate_b_passed": gate_b_passed,
            "gate_b_warning": None if gate_b_passed else "gate_b_not_passed_shadow_research_only",
            "demo_enabled": False,
        }

    def shadow_session_report(self, run_id: str) -> dict[str, object]:
        """The latest persisted shadow session summary (P2O), or available=False if none yet."""
        if self.get(run_id) is None:
            raise KeyError(run_id)
        report = self._read_artifact_json(run_id, "shadow_session_report.json")
        if report is None:
            return {"run_id": run_id, "available": False}
        return {"run_id": run_id, "available": True, "report": report}

    def gate_c(self, run_id: str) -> dict[str, object]:
        """Gate C (shadow -> demo) readiness over accumulated shadow sessions (P2O). Demo locked."""
        if self.get(run_id) is None:
            raise KeyError(run_id)
        sessions = self._shadow_sessions(run_id)
        result = evaluate_gate_c(
            sessions, gate_b_passed=self._gate_b_passed(run_id), bot_instance_id=self.instance,
        )
        return {"run_id": run_id, "gate_c": result.to_dict()}

    def _gate_b_passed(self, run_id: str) -> bool:
        gb = self.gate_b(run_id).get("gate_b")
        return bool(gb.get("passed")) if isinstance(gb, dict) else False

    def start_demo_session(
        self,
        run_id: str,
        *,
        demo_gates: DemoGateResult,
        adapter: DemoExecutionAdapter,
        place: bool = False,
        starting_equity: Decimal = Decimal("100"),
    ) -> dict[str, object]:
        """Run the CANONICAL demo path (P2P-wire): selected candidates -> PortfolioRiskManager ->
        demo adapter, double-latched by ``demo_gates`` and ``place``.

        The caller (dashboard, which has Settings) builds ``demo_gates`` and supplies the adapter
        (the real Bybit demo client only when gated + enabled + place; otherwise a no-op/fake so
        nothing reaches the network). Dry-run by default; demo/mainnet stay locked.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        versioned = self._read_artifact_json(run_id, "universe_50_versioned.json")
        if versioned is None:
            return {"run_id": run_id, "started": False, "reason": "universe_not_built_yet"}
        raw_symbols = versioned.get("symbols")
        symbols = [str(s) for s in raw_symbols] if isinstance(raw_symbols, list) else []
        disabled = _disabled_symbols(self.universe_health_check(run_id))
        data_dir = effective_historical_data_path(run, self.context)
        candles = (
            {s: r.candles for s, r in load_directory(data_dir, symbols).items() if r.candles}
            if data_dir is not None else {}
        )
        session_id = new_id()
        universe_id = str(versioned.get("universe_id", run_id))
        place_effective = place and demo_gates.allowed
        scorer = self._signal_quality_scorer(run_id)
        regime_scorer = self._regime_confidence_scorer(run_id)

        def _work() -> None:
            try:
                selected, excluded = selected_candidates(
                    candles, disabled_symbols=sorted(disabled), ml_scorer=scorer,
                    regime_confidence_scorer=regime_scorer,
                )
                manager = build_research_manager(symbols or ["BTCUSDT"], TradingMode.bybit_demo)
                runner = CanonicalDemoRunner(
                    # place_effective = place AND gates.allowed: never send unless both hold.
                    adapter=adapter, manager=manager, gates=demo_gates,
                    order_prefix="CBOT_OPUS", event_sink=self.events, place=place_effective,
                )
                outcome = runner.run(selected, account=AccountState.fresh(starting_equity))
                report = {
                    "session_id": session_id, "universe_id": universe_id,
                    "trading_mode": TradingMode.bybit_demo.value, "demo_enabled": False,
                    "place_requested": place, "place_effective": place_effective,
                    "gates_allowed": demo_gates.allowed, "gate_blockers": demo_gates.blockers,
                    "health_excluded_symbols": excluded,
                    "candidates_selected": len(selected), "result": outcome.to_dict(),
                    "mainnet": False,
                }
                self._write_artifact_json(run_id, "demo_session_report.json", report)
            except Exception as exc:
                self._emit("demo.runner.failed", runner_id=session_id, status="failed",
                           summary={"error": str(exc)[:200]})

        if self.inline_jobs:
            _work()
        else:
            threading.Thread(
                target=_work, name=f"demo-session-{session_id}", daemon=True
            ).start()
        return {
            "run_id": run_id, "started": True, "session_id": session_id,
            "universe_id": universe_id, "gates_allowed": demo_gates.allowed,
            "gate_blockers": demo_gates.blockers, "place_requested": place,
            "place_effective": place_effective, "demo_enabled": False, "mainnet": False,
        }

    def demo_session_report(self, run_id: str) -> dict[str, object]:
        """The latest persisted canonical demo session report (P2P-wire), or available=False."""
        if self.get(run_id) is None:
            raise KeyError(run_id)
        report = self._read_artifact_json(run_id, "demo_session_report.json")
        if report is None:
            return {"run_id": run_id, "available": False}
        return {"run_id": run_id, "available": True, "report": report}

    def _shadow_sessions(self, run_id: str) -> list[dict[str, object]]:
        return self._accumulated_sessions(run_id, "shadow_sessions.json")

    def _append_shadow_session(self, run_id: str, summary: dict[str, object]) -> None:
        self._append_session(
            run_id, "shadow_sessions.json", summary,
            keys=("session_id", "created_at", "shadow_signals", "valid_intents",
                  "invalid_intents", "symbols_in_scope"),
        )

    def _accumulated_sessions(self, run_id: str, name: str) -> list[dict[str, object]]:
        path = safe_artifact_path(self.artifacts_dir, run_id, name)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return []
        return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else []

    def _paper_sessions(self, run_id: str) -> list[dict[str, object]]:
        """All accumulated paper session summaries for a run (P2N), oldest first."""
        return self._accumulated_sessions(run_id, "paper_sessions.json")

    def _append_paper_session(self, run_id: str, summary: dict[str, object]) -> None:
        self._append_session(
            run_id, "paper_sessions.json", summary,
            keys=("session_id", "created_at", "trade_count", "candidates_recorded",
                  "duplicate_decisions", "no_trade_decisions", "symbols_traded"),
        )

    def _append_session(
        self, run_id: str, name: str, summary: dict[str, object], *, keys: tuple[str, ...]
    ) -> None:
        """Atomically append a compact session record to its accumulator (audit P2P: locked RMW)."""
        with self._session_append_lock:
            sessions = self._accumulated_sessions(run_id, name)
            sessions.append({k: summary.get(k) for k in keys})
            self._write_artifact_json(run_id, name, sessions)

    def _write_artifact_json(self, run_id: str, name: str, payload: object) -> None:
        path = safe_artifact_path(self.artifacts_dir, run_id, name)  # traversal-safe write
        path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write: a concurrent session/reader never sees a half-written artifact (temp +
        # replace on one filesystem). The accumulators are also lock-guarded in _append_session.
        tmp = path.with_name(f".{path.name}.{new_id()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, default=str))
        tmp.replace(path)

    def _signal_quality_scorer(self, run_id: str):  # type: ignore[no-untyped-def]
        """Trained signal-quality scorer for this run (P2Q-wire), or None -> rules-only ranking.

        Loaded from the run's signal_quality_model.pkl (written by ML_TRAINING). The scorer only
        advises ranking; it can never lift a sub-gate rules_score (enforced in hybrid_score).
        """
        return load_signal_quality_scorer(self.artifacts_dir / run_id)

    def _regime_confidence_scorer(self, run_id: str):  # type: ignore[no-untyped-def]
        """Trained regime-confidence overlay for this run (R7), or None -> no overlay.

        Loaded from the run's regime_confidence_model.pkl, which ML_TRAINING writes ONLY when the
        overlay's walk-forward calibration gate passes (CLAUDE.md §10: disabled by default until
        walk-forward passes). The overlay can only nudge confidence by ±0.10; it never changes the
        active regime, converts no-trade to tradeable, or bypasses any gate.
        """
        return load_regime_confidence_scorer(self.artifacts_dir / run_id)

    def _read_artifact_json(self, run_id: str, name: str) -> dict[str, object] | None:
        path = safe_artifact_path(self.artifacts_dir, run_id, name)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    # ----------------------------------------------------- resumable list (P2D)
    def list_run_summaries(self, *, limit: int = 100) -> list[dict[str, object]]:
        """Compact list for the resume screen: status, current step, active job, ml_ready."""
        out: list[dict[str, object]] = []
        for run in self.list_runs(limit=limit):
            active = self.executor.active_job(run.run_id)
            blockers = run.gate_results.get("ml_blockers", [])
            out.append(
                {
                    "run_id": run.run_id,
                    "status": run.status.value,
                    "current_step": run.current_step,
                    "created_at": run.created_at.isoformat(),
                    "updated_at": run.updated_at.isoformat(),
                    "ml_ready": bool(run.gate_results.get("ml_ready", False)),
                    "blockers_count": len(blockers) if isinstance(blockers, list) else 0,
                    "active_job": active.to_dict() if active else None,
                    "completed_steps": run.completed_steps,
                }
            )
        return out

    def set_params(
        self,
        run_id: str,
        *,
        input_data_path: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        universe_size: int | None = None,
    ) -> WorkflowRun:
        """Change a run's input params; previously-passed steps become STALE (must be re-run)."""
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if input_data_path is not None:
            run.input_data_path = input_data_path
        if start_date is not None:
            run.start_date = start_date
        if end_date is not None:
            run.end_date = end_date
        if universe_size is not None:
            run.universe_size = universe_size
        run.updated_at = utcnow()
        wf.recompute(run)  # marks passed-but-now-stale steps STALE
        self._persist(run)
        # Any in-flight job ran under the old params - cancel it so stale evidence is not produced.
        active = self.executor.active_job(run_id)
        if active is not None:
            self.executor.cancel(run_id, active.job_id)
        return self.get(run_id) or run
