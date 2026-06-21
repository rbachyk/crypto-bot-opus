"""Durable background executor for research workflow steps (P2C).

A long step (candidate generation over a 50-symbol window) must not block the HTTP request. The
executor runs each step as a background :class:`~crypto_trading_bot.research.jobs.WorkflowJob`:
enqueue creates a ``QUEUED`` row and returns immediately; a worker then marks it ``RUNNING``,
reports monotonic progress + heartbeats, checks the cancel flag at safe checkpoints, writes
artifacts, applies the result to the workflow state, and finishes ``PASSED`` / ``FAILED`` /
``CANCELLED`` - never auto-running the next step.

``inline=True`` (tests) queues jobs without a thread; call :meth:`drain` / :meth:`run_next` to
process them deterministically. ``inline=False`` runs a single daemon worker thread (the GIL
serialises the CPU-bound steps anyway, and one active job per run is enforced regardless).

Research-only: no orders, no demo/mainnet, no live exchange calls. Errors are sanitised before
they are stored, so an env value / API key / DB URL can never leak into a job_result.
"""

from __future__ import annotations

import json
import queue
import re
import threading
from collections import deque
from typing import TYPE_CHECKING

from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.repositories import ResearchWorkflowJobRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.research import jobs as jb
from crypto_trading_bot.research import workflow as wf
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.research.jobs import JobStatus, WorkflowJob
from crypto_trading_bot.research.steps import (
    Progress,
    StepCancelledError,
    StepContext,
    StepResult,
    execute,
)
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep

if TYPE_CHECKING:
    from crypto_trading_bot.research.service import ResearchWorkflowService

logger = get_logger(__name__)

_SECRET_RE = re.compile(
    r"(://[^:@\s]+:[^@\s]+@)|((?:API[_-]?KEY|SECRET|PASSWORD|TOKEN|DATABASE_URL)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)


def sanitize_error(message: str) -> str:
    """Redact anything that looks like a credential, and cap the length (no secrets in errors)."""
    return _SECRET_RE.sub("[REDACTED]", message)[:1000]


class JobActiveError(Exception):
    """Raised when a run already has an active (queued/running) job."""


class ResearchJobExecutor:
    """Runs workflow steps as durable background jobs (inline for tests; daemon thread)."""

    def __init__(
        self,
        database: Database,
        service: ResearchWorkflowService,
        *,
        context: StepContext,
        bot_instance_id: str = "opus",
        worker_id: str = "research-worker",
        inline: bool = False,
        event_sink: EventSink | None = None,
    ) -> None:
        self.database = database
        self.service = service
        self.context = context
        self.instance = bot_instance_id
        self.worker_id = worker_id
        self.inline = inline
        self.events = event_sink
        self._inline_queue: deque[str] = deque()
        self._queue: queue.Queue[str] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()

    def _emit(self, event_type: str, job: WorkflowJob, **extra: object) -> None:
        """Publish a job/step event (no-op without an event sink). Never raises."""
        if self.events is None:
            return
        self.events.emit(
            event_type, run_id=job.run_id, job_id=job.job_id, step_id=job.step_id,
            status=job.status.value, progress_percent=job.progress_percent,
            message=job.progress_message, **extra,
        )

    # ------------------------------------------------------------- enqueue
    def enqueue(self, run_id: str, step: WorkflowStep) -> WorkflowJob:
        run = self.service.get(run_id)
        if run is None:
            raise KeyError(run_id)
        reason = wf.blocked_reason(step, run)
        if reason is not None:
            from crypto_trading_bot.research.service import StepBlockedError

            raise StepBlockedError(step, reason)
        if step not in wf.IMPLEMENTED_STEPS:
            from crypto_trading_bot.research.service import StepBlockedError

            raise StepBlockedError(step, "step_not_implemented_in_this_phase")
        with self.database.session() as session:
            if ResearchWorkflowJobRepository(session).active_for_run(
                bot_instance_id=self.instance, run_id=run_id
            ) is not None:
                raise JobActiveError(f"run {run_id} already has an active job")

        job = WorkflowJob(
            job_id=new_id(), run_id=run_id, step_id=step.value, status=JobStatus.queued,
            created_at=utcnow(), progress_percent=0, progress_message="queued",
        )
        self._save_job(job, create=True)
        self._emit("job.queued", job)
        if self.inline:
            self._inline_queue.append(job.job_id)
        else:
            self._queue.put(job.job_id)
            self._ensure_worker()
        return job

    # ------------------------------------------------------- inline driving
    def run_next(self) -> None:
        if self._inline_queue:
            self._process(self._inline_queue.popleft())

    def drain(self) -> None:
        while self._inline_queue:
            self._process(self._inline_queue.popleft())

    # ----------------------------------------------------------- worker
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._loop, name="research-worker", daemon=True
                )
                self._worker.start()

    def _loop(self) -> None:
        while True:
            try:
                job_id = self._queue.get(timeout=1.0)
            except queue.Empty:
                return
            self._process(job_id)

    # ------------------------------------------------------------ process
    def _process(self, job_id: str) -> None:
        job = self._load_job(job_id)
        if job is None:
            return
        step = WorkflowStep(job.step_id)
        # A cancel that arrived while still queued: never start it.
        if job.cancel_requested or job.status == JobStatus.cancelled:
            self._finish_cancelled(job, step)
            return

        job.status = JobStatus.running
        job.worker_id = self.worker_id
        job.started_at = utcnow()
        job.heartbeat_at = utcnow()
        job.progress_percent = max(job.progress_percent, 0)
        self._save_job(job)

        run = self.service.get(job.run_id)
        if run is None:
            return
        logger.info(
            "research_step_started",
            run_id=job.run_id, step=step.value, job_id=job.job_id, worker_id=self.worker_id,
        )
        self._emit("job.started", job)
        self._emit("workflow.step.started", job)

        def on_update(pct: int, msg: str) -> None:
            job.progress_percent = max(job.progress_percent, pct)
            job.progress_message = msg
            job.heartbeat_at = utcnow()
            # A cancel may have landed in the DB since we last saved; merge it in so this
            # progress write does not clobber the cancel flag (concurrent worker vs. cancel()).
            fresh = self._load_job(job.job_id)
            if fresh is not None and fresh.cancel_requested:
                job.cancel_requested = True
            self._save_job(job)
            self._emit("job.progress", job)

        def on_cancel() -> bool:
            if job.cancel_requested:
                return True
            fresh = self._load_job(job.job_id)
            return bool(fresh and fresh.cancel_requested)

        prog = Progress(on_update=on_update, on_cancel=on_cancel)
        try:
            result = execute(step, run, self.context, prog)
            if result.error is not None:
                self._finish_failed(job, step, result.error)
            elif not result.passed:
                # The step ran cleanly but did not meet its own gate criteria -> FAILED, not PASSED
                # (mirrors the synchronous run_step path; a gate must never auto-pass).
                self._finish_failed(job, step, "step_did_not_pass")
            else:
                self._finish_passed(job, step, result)
        except StepCancelledError:
            self._finish_cancelled(job, step)
        except Exception as exc:
            self._finish_failed(job, step, f"{type(exc).__name__}: {exc}")

    def _finish_passed(self, job: WorkflowJob, step: WorkflowStep, result: StepResult) -> None:
        self.service.apply_result(job.run_id, step, result, StepStatus.passed, job_id=job.job_id)
        job.status = JobStatus.passed
        job.progress_percent = 100
        job.progress_message = "done"
        job.finished_at = utcnow()
        job.artifact_paths = [f"{job.run_id}/{f}" for f in result.artifacts.values()]
        job.result = {"summary": result.summary, "gate_results": result.gate_results}
        self._save_job(job)
        self._write_job_result(job)
        logger.info(
            "research_step_passed",
            run_id=job.run_id, step=step.value, job_id=job.job_id, summary=result.summary,
        )
        self._emit("job.passed", job, summary=result.summary)
        self._emit("workflow.step.passed", job, summary=result.summary)

    def _finish_failed(self, job: WorkflowJob, step: WorkflowStep, error: str) -> None:
        clean = sanitize_error(error)
        self.service.apply_result(
            job.run_id, step, StepResult(passed=False, error=clean), StepStatus.failed
        )
        job.status = JobStatus.failed
        job.error_message = clean
        job.finished_at = utcnow()
        self._save_job(job)
        self._write_job_result(job)
        logger.warning(
            "research_step_failed",
            run_id=job.run_id, step=step.value, job_id=job.job_id, error=clean,
            job_result=f"{job.run_id}/job_result.json",
        )
        self._emit("job.failed", job, summary={"error": clean})
        self._emit("workflow.step.failed", job, summary={"error": clean})

    def _finish_cancelled(self, job: WorkflowJob, step: WorkflowStep) -> None:
        self.service.apply_result(job.run_id, step, StepResult(passed=False), StepStatus.cancelled)
        job.status = JobStatus.cancelled
        job.progress_message = "cancelled"
        job.finished_at = utcnow()
        self._save_job(job)
        self._write_job_result(job)
        self._emit("job.cancelled", job)

    # ------------------------------------------------------------ cancel
    def cancel(self, run_id: str, job_id: str) -> WorkflowJob:
        job = self._load_job(job_id)
        if job is None or job.run_id != run_id:
            raise KeyError(job_id)
        if job.status == JobStatus.queued:
            job.cancel_requested = True
            job.status = JobStatus.cancelled
            job.finished_at = utcnow()
            job.progress_message = "cancelled"
            self._save_job(job)
            # also apply CANCELLED to the step so it is not left blocked/running.
            self._finish_cancelled(job, WorkflowStep(job.step_id))
        elif job.status in (JobStatus.running, JobStatus.cancel_requested):
            job.cancel_requested = True
            job.status = JobStatus.cancel_requested
            self._save_job(job)
            self._emit("job.cancel_requested", job)
        return self._load_job(job_id) or job

    def mark_stale(self, job: WorkflowJob) -> WorkflowJob:
        """Mark a job (and its step) STALE - never PASSED - for the heartbeat reaper (P2D)."""
        step = WorkflowStep(job.step_id)
        self.service.apply_result(
            job.run_id, step, StepResult(passed=False, error="job_heartbeat_stale"),
            StepStatus.stale,
        )
        job.status = JobStatus.stale
        job.cancel_requested = True
        job.progress_message = "stale: heartbeat expired"
        job.error_message = "job_heartbeat_stale"
        job.finished_at = utcnow()
        self._save_job(job)
        self._write_job_result(job)
        self._emit("workflow.step.stale", job, summary={"error": "job_heartbeat_stale"})
        return job

    def running_or_cancel_requested(self) -> list[WorkflowJob]:
        with self.database.session() as session:
            rows = ResearchWorkflowJobRepository(session).running_or_cancel_requested(
                bot_instance_id=self.instance
            )
            return [jb.load(dict(r.state)) for r in rows]

    def worker_alive(self) -> bool:
        """True if the in-process daemon worker thread is running (non-inline mode only)."""
        return self._worker is not None and self._worker.is_alive()

    def count_stale(self) -> int:
        with self.database.session() as session:
            return ResearchWorkflowJobRepository(session).count_by_status(
                JobStatus.stale.value, bot_instance_id=self.instance
            )

    def request_cancel_flag(self, job_id: str) -> None:
        """Set just the cancel flag (used by tests to simulate a cancel arriving mid-run)."""
        job = self._load_job(job_id)
        if job is not None:
            job.cancel_requested = True
            self._save_job(job)

    # ------------------------------------------------------- persistence
    def list_jobs(self, run_id: str) -> list[WorkflowJob]:
        with self.database.session() as session:
            rows = ResearchWorkflowJobRepository(session).for_run(
                bot_instance_id=self.instance, run_id=run_id
            )
            return [jb.load(dict(r.state)) for r in rows]

    def get_job(self, job_id: str) -> WorkflowJob | None:
        return self._load_job(job_id)

    def poll_db(self) -> int:
        """Process every QUEUED job in the DB (standalone CLI worker); return how many ran."""
        with self.database.session() as session:
            job_ids = [
                j.job_id
                for j in ResearchWorkflowJobRepository(session).queued(
                    bot_instance_id=self.instance
                )
            ]
        for job_id in job_ids:
            self._process(job_id)
        return len(job_ids)

    def active_job(self, run_id: str) -> WorkflowJob | None:
        with self.database.session() as session:
            row = ResearchWorkflowJobRepository(session).active_for_run(
                bot_instance_id=self.instance, run_id=run_id
            )
            return jb.load(dict(row.state)) if row is not None else None

    def _save_job(self, job: WorkflowJob, *, create: bool = False) -> None:
        payload = jb.dump(job)
        with self.database.session() as session:
            repo = ResearchWorkflowJobRepository(session)
            if create:
                repo.create(
                    bot_instance_id=self.instance, job_id=job.job_id, run_id=job.run_id,
                    step_id=job.step_id, status=job.status.value,
                    progress_percent=job.progress_percent, cancel_requested=job.cancel_requested,
                    worker_id=job.worker_id, heartbeat_at=job.heartbeat_at,
                    started_at=job.started_at, finished_at=job.finished_at,
                    error_message=job.error_message, state=payload,
                )
                return
            row = repo.by_job_id(job.job_id, bot_instance_id=self.instance)
            if row is not None:
                repo.update(
                    row, status=job.status.value, progress_percent=job.progress_percent,
                    cancel_requested=job.cancel_requested, worker_id=job.worker_id,
                    heartbeat_at=job.heartbeat_at, started_at=job.started_at,
                    finished_at=job.finished_at, error_message=job.error_message, state=payload,
                )

    def _load_job(self, job_id: str) -> WorkflowJob | None:
        with self.database.session() as session:
            row = ResearchWorkflowJobRepository(session).by_job_id(
                job_id, bot_instance_id=self.instance
            )
            return jb.load(dict(row.state)) if row is not None else None

    def _write_job_result(self, job: WorkflowJob) -> None:
        job_dir = self.context.artifacts_dir / job.run_id / "jobs" / job.job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "job_result.json").write_text(json.dumps(job.to_dict(), indent=2, default=str))
