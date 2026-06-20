"""Research workflow service: create runs, execute dependency-locked steps, persist state (P2B).

This is the canonical control surface behind the dashboard/API. It enforces the dependency graph (a
blocked step cannot be run), executes only the implemented steps, persists the workflow state to the
DB, and - critically - **never auto-promotes**: running one step does not start the next. The
offline CLIs remain a manual fallback; this service is how research is meant to be driven.
"""

from __future__ import annotations

from pathlib import Path

from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.repositories import ResearchWorkflowRunRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research import workflow as wf
from crypto_trading_bot.research.executor import ResearchJobExecutor
from crypto_trading_bot.research.jobs import WorkflowJob
from crypto_trading_bot.research.steps import StepContext, StepResult, execute
from crypto_trading_bot.research.workflow import StepStatus, WorkflowRun, WorkflowStep

DEFAULT_ARTIFACTS_DIR = Path("data/research_runs")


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
    ) -> None:
        self.database = database
        self.instance = bot_instance_id
        self.artifacts_dir = artifacts_dir
        self.context = context or StepContext(artifacts_dir=artifacts_dir)
        self.executor = ResearchJobExecutor(
            database, self, context=self.context, bot_instance_id=bot_instance_id,
            inline=inline_jobs,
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
        universe_size: int = 50,
    ) -> WorkflowRun:
        run = wf.new_run(
            new_id(), utcnow(), input_data_path=input_data_path, start_date=start_date,
            end_date=end_date, universe_size=universe_size,
        )
        self._persist(run, create=True)
        return run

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
        self, run_id: str, step: WorkflowStep, result: StepResult, status: StepStatus
    ) -> WorkflowRun:
        """Write a step's result into the workflow state and recompute locks (no auto-promotion).

        A successful (re)run marks any downstream step that had passed as STALE - its evidence now
        predates fresh artifacts and must be re-run.
        """
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        state = run.steps[step]
        state.last_run_at = utcnow()
        state.summary = result.summary
        state.artifacts = list(result.artifacts.values())
        state.params_hash = run.params_hash()
        state.status = status
        if status == StepStatus.passed:
            run.artifacts.update(
                {name: f"{run.run_id}/{fname}" for name, fname in result.artifacts.items()}
            )
            run.gate_results.update(result.gate_results)
            if step == WorkflowStep.universe_selection and result.selected_symbols:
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
