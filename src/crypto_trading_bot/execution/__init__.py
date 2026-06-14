"""Execution layer.

* Phase 6 — paper & shadow trading (simulated only): no real orders, no
  credentials. The risk engine remains the final authority.
* Phase 8 — Bybit **demo** execution: real demo/test orders via
  :class:`DemoBroker`, with reconciliation. Demo only; mainnet stays disabled.
"""

from __future__ import annotations

from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.demo_broker import DemoBroker, FlattenResult, OrderResult
from crypto_trading_bot.execution.models import (
    OrderIntent,
    RunConfig,
    RunMode,
    RunResult,
)
from crypto_trading_bot.execution.reconciliation import (
    InternalOrderView,
    ReconcileItem,
    ReconcileReport,
    ReconcileStatus,
    reconcile_orders,
    reconcile_positions,
)
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.execution.runner import TradingRunner
from crypto_trading_bot.execution.session import run_trading_session
from crypto_trading_bot.execution.state import can_transition, is_terminal, next_state

__all__ = [
    "DemoBroker",
    "FlattenResult",
    "InternalOrderView",
    "OperationalRecorder",
    "OrderIntent",
    "OrderResult",
    "ReconcileItem",
    "ReconcileReport",
    "ReconcileStatus",
    "RunConfig",
    "RunMode",
    "RunResult",
    "SimulatedBroker",
    "TradingRunner",
    "can_transition",
    "is_terminal",
    "next_state",
    "reconcile_orders",
    "reconcile_positions",
    "run_trading_session",
]
