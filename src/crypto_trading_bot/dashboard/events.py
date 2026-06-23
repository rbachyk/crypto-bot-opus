"""In-process event bus + SSE plumbing for the dashboard (P2K).

Replaces dashboard polling with server-pushed events. The research executor/service publish
workflow/job lifecycle events through the :class:`~crypto_trading_bot.research.event_sink.EventSink`
protocol; the dashboard subscribes once over Server-Sent Events and updates the UI from the pushed
payloads. No polling, no private exchange access - this only moves already-computed state to the
browser.

Design:

* :class:`EventBus` is thread-safe: the worker thread calls :meth:`emit`; async SSE generators read
  from per-subscriber queues. A bounded ring buffer of recent events lets a (re)connecting client
  replay what it missed (deterministic to test, and survives a dropped connection).
* Events are filtered per subscriber by ``run_id`` when the subscription is scoped to one workflow.
"""

from __future__ import annotations

import contextlib
import json
import queue
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.research.event_sink import EventSink

# Canonical event types (P2K §2). Kept as plain strings so callers stay decoupled from this module.
WORKFLOW_EVENT_TYPES: tuple[str, ...] = (
    "workflow.created", "workflow.updated",
    "workflow.step.started", "workflow.step.progress", "workflow.step.passed",
    "workflow.step.failed", "workflow.step.blocked", "workflow.step.stale",
    "job.queued", "job.started", "job.progress", "job.heartbeat",
    "job.cancel_requested", "job.cancelled", "job.failed", "job.passed", "job.deleted",
    "artifact.created", "artifact.superseded", "gate.updated",
    "worker.status", "reaper.status",
)
RUNNER_EVENT_TYPES: tuple[str, ...] = (
    *(
        f"{kind}.runner.{action}"
        for kind in ("paper", "backtest", "demo", "shadow")
        for action in (
            "started", "progress", "paused", "resumed",
            "cancelled", "deleted", "completed", "failed",
        )
    ),
    "demo.runner.locked",
)
EVENT_TYPES: frozenset[str] = frozenset(WORKFLOW_EVENT_TYPES + RUNNER_EVENT_TYPES)

_RING_SIZE = 512  # recent events retained for reconnect replay


def emit_backtest_runner_event(
    sink: EventSink | None, action: str, run_id: str, **extra: object
) -> None:
    """Publish a ``backtest.runner.<action>`` event (experiment/carry); no-op without a sink."""
    if sink is not None:
        sink.emit(f"backtest.runner.{action}", runner_id=run_id, **extra)


@dataclass(frozen=True)
class Event:
    """One server-pushed event. ``event_id`` is monotonic-ish (used as the SSE id for replay)."""

    event_type: str
    seq: int
    event_id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    run_id: str | None = None
    job_id: str | None = None
    runner_id: str | None = None
    step_id: str | None = None
    status: str | None = None
    progress_percent: int | None = None
    message: str | None = None
    summary: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "event_type": self.event_type, "seq": self.seq,
            "created_at": self.created_at, "run_id": self.run_id, "job_id": self.job_id,
            "runner_id": self.runner_id, "step_id": self.step_id, "status": self.status,
            "progress_percent": self.progress_percent, "message": self.message,
            "summary": self.summary,
        }

    def to_sse(self) -> str:
        """Render as an SSE frame: an id + event name + JSON data, terminated by a blank line."""
        return (
            f"id: {self.seq}\n"
            f"event: {self.event_type}\n"
            f"data: {json.dumps(self.to_dict(), default=str)}\n\n"
        )


@dataclass(eq=False)  # identity-hashed so each connection is a distinct set member
class Subscription:
    """A single SSE connection's view: an optional run filter and a bounded delivery queue."""

    run_id: str | None
    queue: queue.Queue[Event]

    def matches(self, event: Event) -> bool:
        # A run-scoped subscription also sees unscoped events (worker/reaper status).
        return self.run_id is None or event.run_id is None or event.run_id == self.run_id


class EventBus:
    """Thread-safe fan-out of workflow/job/runner events to SSE subscribers."""

    def __init__(self, *, ring_size: int = _RING_SIZE, queue_maxsize: int = 1000) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[Subscription] = set()
        self._ring: deque[Event] = deque(maxlen=ring_size)
        self._seq = 0
        self._queue_maxsize = queue_maxsize

    # ---- publish side (called from the worker thread; must never raise to the caller) ----
    def emit(self, event_type: str, **payload: object) -> None:
        with contextlib.suppress(Exception):  # publishing is best-effort; never break execution
            with self._lock:
                self._seq += 1
                event = self._build(event_type, self._seq, payload)
                self._ring.append(event)
                targets = [s for s in self._subscribers if s.matches(event)]
            for sub in targets:
                with contextlib.suppress(queue.Full):  # a slow client must never block the worker
                    sub.queue.put_nowait(event)

    @staticmethod
    def _build(event_type: str, seq: int, payload: dict[str, object]) -> Event:
        def s(key: str) -> str | None:
            v = payload.get(key)
            return None if v is None else str(v)

        pct = payload.get("progress_percent")
        summary = payload.get("summary")
        return Event(
            event_type=event_type, seq=seq,
            run_id=s("run_id"), job_id=s("job_id"), runner_id=s("runner_id"),
            step_id=s("step_id"), status=s("status"), message=s("message"),
            progress_percent=int(pct) if isinstance(pct, int) else None,
            summary=summary if isinstance(summary, dict) else None,
        )

    # ---- subscribe side (SSE endpoints) ----
    def subscribe(self, run_id: str | None = None) -> Subscription:
        sub = Subscription(run_id=run_id, queue=queue.Queue(maxsize=self._queue_maxsize))
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def recent(self, run_id: str | None = None, *, after_seq: int = 0) -> list[Event]:
        """Replay buffer for a (re)connecting client: events after ``after_seq``, run-filtered."""
        with self._lock:
            return [
                e for e in self._ring
                if e.seq > after_seq and (run_id is None or e.run_id is None or e.run_id == run_id)
            ]

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
