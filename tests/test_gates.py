"""Tests for the deterministic pre-trade gates."""

from __future__ import annotations

from crypto_trading_bot.domain.enums import RejectReason
from crypto_trading_bot.domain.models import GateContext
from crypto_trading_bot.safety.gates import evaluate_entry_gates


def test_clean_state_allows_entry() -> None:
    result = evaluate_entry_gates(GateContext())
    assert result.allowed is True
    assert result.reason is None


def test_emergency_stop_blocks_trading() -> None:
    result = evaluate_entry_gates(GateContext(emergency_stop_active=True))
    assert result.allowed is False
    assert result.reason is RejectReason.emergency_stop_active


def test_emergency_stop_takes_precedence() -> None:
    # Even with multiple problems, emergency stop is the dominant reason.
    ctx = GateContext(
        emergency_stop_active=True,
        trading_enabled=False,
        exchange_connected=False,
        data_age_seconds=10_000,
    )
    assert evaluate_entry_gates(ctx).reason is RejectReason.emergency_stop_active


def test_trading_disabled_blocks_entry() -> None:
    result = evaluate_entry_gates(GateContext(trading_enabled=False))
    assert result.allowed is False
    assert result.reason is RejectReason.trading_disabled


def test_new_entries_paused_blocks_entry() -> None:
    result = evaluate_entry_gates(GateContext(new_entries_paused=True))
    assert result.reason is RejectReason.new_entries_paused


def test_disconnected_exchange_blocks_entry() -> None:
    result = evaluate_entry_gates(GateContext(exchange_connected=False))
    assert result.reason is RejectReason.exchange_disconnected


def test_stale_data_blocks_trading() -> None:
    ctx = GateContext(data_age_seconds=120.0, max_data_age_seconds=60.0)
    result = evaluate_entry_gates(ctx)
    assert result.allowed is False
    assert result.reason is RejectReason.stale_data


def test_fresh_data_within_limit_allows_entry() -> None:
    ctx = GateContext(data_age_seconds=30.0, max_data_age_seconds=60.0)
    assert evaluate_entry_gates(ctx).allowed is True
