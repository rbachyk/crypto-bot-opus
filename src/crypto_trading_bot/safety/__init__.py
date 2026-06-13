"""Deterministic safety primitives: pre-trade gates and order ownership.

The safety layer is intentionally free of strategy logic and external I/O so it
can be exhaustively unit-tested. The deterministic risk engine (later phase) has
final authority over every trade; ML may only propose or filter.
"""

from __future__ import annotations

from crypto_trading_bot.safety.gates import evaluate_entry_gates
from crypto_trading_bot.safety.ownership import (
    OrderOwnershipError,
    assert_owned_client_order_id,
    build_client_order_id,
    owns_client_order_id,
)

__all__ = [
    "OrderOwnershipError",
    "assert_owned_client_order_id",
    "build_client_order_id",
    "evaluate_entry_gates",
    "owns_client_order_id",
]
