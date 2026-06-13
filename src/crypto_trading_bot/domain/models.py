"""Lightweight domain models used by pre-trade gates.

These are intentionally minimal placeholders for Phase 1. Richer models
(positions, orders, fills, trades) arrive in later phases alongside persistence.
"""

from __future__ import annotations

from dataclasses import dataclass

from crypto_trading_bot.domain.enums import RejectReason


@dataclass(frozen=True)
class GateContext:
    """Runtime state evaluated before allowing a new entry.

    All values are supplied by the caller (data layer / risk state) — this object
    holds no global state and performs no I/O, which keeps it trivially testable.
    """

    trading_enabled: bool = True
    new_entries_paused: bool = False
    emergency_stop_active: bool = False
    exchange_connected: bool = True
    data_age_seconds: float = 0.0
    max_data_age_seconds: float = 60.0


@dataclass(frozen=True)
class GateResult:
    """Outcome of a deterministic gate evaluation."""

    allowed: bool
    reason: RejectReason | None = None

    def __post_init__(self) -> None:
        if self.allowed and self.reason is not None:
            raise ValueError("An allowed GateResult must not carry a reject reason")
        if not self.allowed and self.reason is None:
            raise ValueError("A blocked GateResult must carry a reject reason")
