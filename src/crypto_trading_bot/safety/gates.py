"""Deterministic pre-trade gates.

These checks run *before* any position sizing and answer a single question:
"is the system in a state where opening a new entry is even permissible?".
They are ordered most-critical-first so the returned reason is the dominant one.
"""

from __future__ import annotations

from crypto_trading_bot.domain.enums import RejectReason
from crypto_trading_bot.domain.models import GateContext, GateResult


def evaluate_entry_gates(ctx: GateContext) -> GateResult:
    """Return whether a new entry is allowed given the current runtime state.

    Pure function: no I/O, no global state, fully deterministic.
    """
    if ctx.emergency_stop_active:
        return GateResult(allowed=False, reason=RejectReason.emergency_stop_active)
    if not ctx.trading_enabled:
        return GateResult(allowed=False, reason=RejectReason.trading_disabled)
    if ctx.new_entries_paused:
        return GateResult(allowed=False, reason=RejectReason.new_entries_paused)
    if not ctx.exchange_connected:
        return GateResult(allowed=False, reason=RejectReason.exchange_disconnected)
    if ctx.data_age_seconds > ctx.max_data_age_seconds:
        return GateResult(allowed=False, reason=RejectReason.stale_data)
    return GateResult(allowed=True, reason=None)
