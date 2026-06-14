"""Order lifecycle state machine (Phase 8).

States (``ExecState`` lives in ``domain.enums`` so both the exchange mapper and the
execution layer share it):

``created → submitted → acknowledged → partially_filled → filled``
with branches to ``cancel_requested → cancelled``, ``rejected``, ``expired``,
``failed``, and ``unknown_requires_reconciliation``.

Any state may transition to ``unknown_requires_reconciliation`` (we never silently
assume a state we cannot verify).
"""

from __future__ import annotations

from crypto_trading_bot.domain.enums import ExecState

TERMINAL_STATES: frozenset[ExecState] = frozenset(
    {
        ExecState.filled,
        ExecState.cancelled,
        ExecState.rejected,
        ExecState.expired,
        ExecState.failed,
    }
)

_ALLOWED: dict[ExecState, frozenset[ExecState]] = {
    ExecState.created: frozenset({ExecState.submitted, ExecState.failed}),
    ExecState.submitted: frozenset(
        {
            ExecState.acknowledged,
            ExecState.partially_filled,
            ExecState.filled,
            ExecState.rejected,
            ExecState.cancel_requested,
            ExecState.cancelled,
            ExecState.expired,
            ExecState.failed,
        }
    ),
    ExecState.acknowledged: frozenset(
        {
            ExecState.partially_filled,
            ExecState.filled,
            ExecState.cancel_requested,
            ExecState.cancelled,
            ExecState.rejected,
            ExecState.expired,
        }
    ),
    ExecState.partially_filled: frozenset(
        {
            ExecState.partially_filled,
            ExecState.filled,
            ExecState.cancel_requested,
            ExecState.cancelled,
            ExecState.expired,
        }
    ),
    ExecState.cancel_requested: frozenset(
        {
            ExecState.cancelled,
            ExecState.filled,
            ExecState.partially_filled,
            ExecState.rejected,
            ExecState.expired,
        }
    ),
}


def is_terminal(state: ExecState) -> bool:
    return state in TERMINAL_STATES


def can_transition(current: ExecState, target: ExecState) -> bool:
    """Whether ``current → target`` is a legal transition.

    Idempotent self-transitions and the escape hatch to
    ``unknown_requires_reconciliation`` are always allowed.
    """
    if target == current or target == ExecState.unknown_requires_reconciliation:
        return True
    if is_terminal(current):
        return False
    return target in _ALLOWED.get(current, frozenset())


def next_state(current: ExecState, observed: ExecState) -> ExecState:
    """Advance to ``observed`` if legal, else flag for reconciliation."""
    return (
        observed if can_transition(current, observed) else ExecState.unknown_requires_reconciliation
    )
