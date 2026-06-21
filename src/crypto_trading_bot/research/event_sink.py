"""Event-sink protocol (P2K).

The research layer (executor/service) publishes workflow/job lifecycle events through this tiny
structural protocol so it never imports the dashboard. The concrete pub/sub implementation lives in
:mod:`crypto_trading_bot.dashboard.events`; tests can pass any object with a matching ``emit``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class EventSink(Protocol):
    """Anything that accepts a published event. ``emit`` must never raise to its caller."""

    def emit(self, event_type: str, **payload: object) -> None: ...
