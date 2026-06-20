"""Research workflow background jobs: status, the in-memory job view, and serialization (P2C).

A long workflow step (candidate generation over a 50-symbol historical window) cannot block the
HTTP request, so each step run is a **durable background job**. This module is the job domain: the
status enum and the :class:`WorkflowJob` value object the worker advances. Execution lives in
:mod:`research.executor`; persistence in the DB ``research_workflow_jobs`` table.

Invariants (enforced by the service/executor): at most one *active* job per run (and per step) at a
time; a job is active while ``QUEUED`` / ``RUNNING`` / ``CANCEL_REQUESTED``. A cancelled job marks
its step ``CANCELLED`` - never ``PASSED``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class JobStatus(StrEnum):
    queued = "QUEUED"
    running = "RUNNING"
    passed = "PASSED"
    failed = "FAILED"
    cancel_requested = "CANCEL_REQUESTED"
    cancelled = "CANCELLED"
    stale = "STALE"


#: A job is "active" (blocks starting another for the same run) in these states.
ACTIVE_STATUSES: frozenset[JobStatus] = frozenset(
    {JobStatus.queued, JobStatus.running, JobStatus.cancel_requested}
)


@dataclass
class WorkflowJob:
    """One background execution of a single workflow step."""

    job_id: str
    run_id: str
    step_id: str
    status: JobStatus = JobStatus.queued
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    progress_percent: int = 0
    progress_message: str = "queued"
    cancel_requested: bool = False
    error_message: str | None = None
    artifact_paths: list[str] = field(default_factory=list)
    worker_id: str | None = None
    heartbeat_at: datetime | None = None
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "run_id": self.run_id,
            "step_id": self.step_id,
            "status": self.status.value,
            "created_at": _iso(self.created_at),
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "progress_percent": self.progress_percent,
            "progress_message": self.progress_message,
            "cancel_requested": self.cancel_requested,
            "error_message": self.error_message,
            "artifact_paths": self.artifact_paths,
            "worker_id": self.worker_id,
            "heartbeat_at": _iso(self.heartbeat_at),
            "result": self.result,
        }


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def dump(job: WorkflowJob) -> dict[str, Any]:
    return job.to_dict()


def load(data: Mapping[str, Any]) -> WorkflowJob:
    return WorkflowJob(
        job_id=str(data["job_id"]),
        run_id=str(data["run_id"]),
        step_id=str(data["step_id"]),
        status=JobStatus(str(data["status"])),
        created_at=_dt(data.get("created_at")),
        started_at=_dt(data.get("started_at")),
        finished_at=_dt(data.get("finished_at")),
        progress_percent=int(data.get("progress_percent", 0)),
        progress_message=str(data.get("progress_message", "")),
        cancel_requested=bool(data.get("cancel_requested", False)),
        error_message=data.get("error_message"),
        artifact_paths=list(data.get("artifact_paths", [])),
        worker_id=data.get("worker_id"),
        heartbeat_at=_dt(data.get("heartbeat_at")),
        result=dict(data.get("result", {})),
    )


def _dt(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
