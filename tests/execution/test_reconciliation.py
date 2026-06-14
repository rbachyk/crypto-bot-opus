"""Reconciliation comparisons and the order state machine."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.domain.enums import ExecState
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition
from crypto_trading_bot.execution.reconciliation import (
    InternalOrderView,
    ReconcileStatus,
    reconcile_orders,
    reconcile_positions,
)
from crypto_trading_bot.execution.state import can_transition, is_terminal, next_state

D = Decimal


def _ex(coid: str, status: ExecState) -> ExchangeOrder:
    return ExchangeOrder(
        coid, f"EX-{coid}", "ETHUSDT", "Buy", "Market", D("1"), D("0"), None, status
    )


def _by_id(items: list) -> dict:
    return {i.client_order_id: i for i in items}


def test_in_sync_and_state_changes() -> None:
    internal = [
        InternalOrderView("CBOT_OPUS-a", ExecState.acknowledged),
        InternalOrderView("CBOT_OPUS-b", ExecState.acknowledged),
    ]
    exchange = [
        _ex("CBOT_OPUS-a", ExecState.acknowledged),
        _ex("CBOT_OPUS-b", ExecState.partially_filled),
    ]
    items = _by_id(reconcile_orders(internal, exchange, prefix="CBOT_OPUS"))
    assert items["CBOT_OPUS-a"].status is ReconcileStatus.in_sync
    assert items["CBOT_OPUS-b"].status is ReconcileStatus.partially_filled


def test_foreign_prefix_flagged_not_managed() -> None:
    items = _by_id(
        reconcile_orders([], [_ex("CBOT_CODEX-1", ExecState.acknowledged)], prefix="CBOT_OPUS")
    )
    item = items["CBOT_CODEX-1"]
    assert item.status is ReconcileStatus.foreign_prefix
    assert item.owned is False


def test_unknown_exchange_order() -> None:
    items = _by_id(
        reconcile_orders([], [_ex("CBOT_OPUS-x", ExecState.acknowledged)], prefix="CBOT_OPUS")
    )
    assert items["CBOT_OPUS-x"].status is ReconcileStatus.unknown_exchange_order


def test_missing_on_exchange() -> None:
    internal = [InternalOrderView("CBOT_OPUS-a", ExecState.acknowledged)]
    items = _by_id(reconcile_orders(internal, [], prefix="CBOT_OPUS"))
    assert items["CBOT_OPUS-a"].status is ReconcileStatus.missing_on_exchange


def test_terminal_internal_orders_not_flagged_missing() -> None:
    internal = [InternalOrderView("CBOT_OPUS-done", ExecState.filled)]
    items = reconcile_orders(internal, [], prefix="CBOT_OPUS")
    assert items == []  # terminal + absent is fine


def test_position_reconciliation() -> None:
    exchange = [ExchangePosition("ETHUSDT", "Buy", D("0.2"), D("2000"), D("0"))]
    assert reconcile_positions({"ETHUSDT": D("0.2")}, exchange) == []
    mismatches = reconcile_positions({"ETHUSDT": D("0.1")}, exchange)
    assert len(mismatches) == 1
    assert mismatches[0].internal_size == D("0.1")
    assert mismatches[0].exchange_size == D("0.2")


# --- state machine ----------------------------------------------------------


def test_state_transitions() -> None:
    assert can_transition(ExecState.submitted, ExecState.acknowledged)
    assert can_transition(ExecState.acknowledged, ExecState.partially_filled)
    assert can_transition(ExecState.partially_filled, ExecState.filled)
    assert can_transition(ExecState.acknowledged, ExecState.cancelled)
    # Terminal states do not advance (except to themselves / unknown).
    assert not can_transition(ExecState.filled, ExecState.partially_filled)
    assert can_transition(ExecState.filled, ExecState.unknown_requires_reconciliation)
    assert is_terminal(ExecState.cancelled)


def test_next_state_flags_illegal() -> None:
    assert next_state(ExecState.filled, ExecState.acknowledged) is (
        ExecState.unknown_requires_reconciliation
    )
    assert next_state(ExecState.submitted, ExecState.filled) is ExecState.filled
