"""Stale-job heartbeat reaper for durable workflow recovery (P2D).

A background worker can die mid-step (process killed, host rebooted) leaving a job stuck in
``RUNNING`` / ``CANCEL_REQUESTED`` forever, which blocks the run (one active job per run). The
reaper finds such jobs whose ``heartbeat_at`` is older than ``stale_after_seconds`` and marks
them **STALE** - and their step STALE - so the run is unblocked and a human can re-run it.

Safety: the reaper never marks a job PASSED and never auto-retries. It only demotes abandoned jobs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from crypto_trading_bot.db.base import utcnow
from crypto_trading_bot.db.session import Database

if TYPE_CHECKING:
    from crypto_trading_bot.research.service import ResearchWorkflowService

DEFAULT_STALE_AFTER_SECONDS = 300


@dataclass
class ReapResult:
    ran_at: datetime
    reaped_job_ids: list[str]
    stale_jobs_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "ran_at": self.ran_at.isoformat(),
            "reaped_job_ids": self.reaped_job_ids,
            "reaped_count": len(self.reaped_job_ids),
            "stale_jobs_count": self.stale_jobs_count,
        }


class ResearchReaper:
    """Finds and demotes abandoned (stale-heartbeat) workflow jobs."""

    def __init__(
        self,
        database: Database,
        service: ResearchWorkflowService,
        *,
        bot_instance_id: str = "opus",
        stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
    ) -> None:
        self.database = database
        self.service = service
        self.instance = bot_instance_id
        self.stale_after_seconds = stale_after_seconds
        self.last_run_at: datetime | None = None

    def reap(self, *, stale_after_seconds: int | None = None) -> ReapResult:
        """Demote every running/cancel-requested job with an expired heartbeat to STALE."""
        threshold = stale_after_seconds if stale_after_seconds is not None else (
            self.stale_after_seconds
        )
        now = utcnow()
        cutoff = now - timedelta(seconds=threshold)
        reaped: list[str] = []
        for job in self.service.executor.running_or_cancel_requested():
            # No heartbeat yet, or a heartbeat older than the cutoff -> the worker is gone.
            if job.heartbeat_at is None or job.heartbeat_at < cutoff:
                self.service.executor.mark_stale(job)
                reaped.append(job.job_id)
        self.last_run_at = now
        return ReapResult(
            ran_at=now,
            reaped_job_ids=reaped,
            stale_jobs_count=self.service.executor.count_stale(),
        )

    def status(self) -> dict[str, object]:
        return {
            "last_reaper_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "stale_after_seconds": self.stale_after_seconds,
            "stale_jobs_count": self.service.executor.count_stale(),
        }
