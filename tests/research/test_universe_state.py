"""Canonical universe state machine: seed, carry-forward, rotate, persistence round-trip."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from crypto_trading_bot.research import universe_state as us
from crypto_trading_bot.research.universe_rotation import SymbolActivity, UniverseSnapshot

pytestmark = pytest.mark.unit

_NOW = datetime(2024, 6, 1, tzinfo=UTC)


def _pool(n: int, *, head: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")) -> list[str]:
    rest = [f"SYM{i:02d}USDT" for i in range(n - len(head))]
    return [*head, *rest]


# --- seed --------------------------------------------------------------------


def test_advance_seeds_when_no_state() -> None:
    pool = _pool(60)
    top = pool[:50]
    res = us.advance(None, top, pool, now=_NOW, size=50)
    assert res.seeded is True
    assert res.symbols == top
    assert res.state.last_rotated_at == _NOW
    assert res.state.rotations == 0
    assert len(res.state.history) == 1 and res.state.history[0].symbols == tuple(top)
    assert res.decision is None


# --- carry-forward (not due) -------------------------------------------------


def test_advance_carries_frozen_universe_when_not_due() -> None:
    pool = _pool(60)
    frozen = pool[:50]
    state = us.UniverseState(symbols=frozen, last_rotated_at=_NOW, updated_at=_NOW)
    # Three weeks later, a different fresh top-50 (reversed tail) must be IGNORED - universe frozen.
    later = _NOW + timedelta(days=21)
    fresh_top = pool[:48] + pool[58:60]  # would-be different selection
    res = us.advance(state, fresh_top, pool, now=later, size=50)
    assert res.seeded is False and res.decision is None
    assert res.symbols == frozen  # unchanged
    assert res.state.last_rotated_at == _NOW  # rotation clock not advanced


def test_carry_forward_drops_delisted_and_backfills() -> None:
    frozen = _pool(50)
    # GONEUSDT was a member but is no longer in the eligible pool -> dropped, backfilled from pool.
    state = us.UniverseState(
        symbols=[*frozen[:49], "GONEUSDT"], last_rotated_at=_NOW, updated_at=_NOW
    )
    pool = _pool(55)  # 55 eligible, GONEUSDT not among them
    res = us.advance(state, pool[:50], pool, now=_NOW + timedelta(days=5), size=50)
    assert "GONEUSDT" not in res.symbols
    assert len(res.symbols) == 50  # size preserved by backfill


# --- rotation (due) ----------------------------------------------------------


def test_advance_rotates_when_due() -> None:
    frozen = _pool(50)
    # Worst 5 current members on every axis are the last five.
    activity = {}
    for i, sym in enumerate(frozen):
        bad = i >= 45
        activity[sym] = SymbolActivity(
            sym,
            liquidity_score=0.1 if bad else 0.9,
            trade_count=0 if bad else 25,
            net_r=-2.0 if bad else 3.0,
        )
    state = us.UniverseState(
        symbols=frozen, last_rotated_at=_NOW, updated_at=_NOW, activity=activity,
        history=[UniverseSnapshot(_NOW, tuple(frozen))],
    )
    # Pool has 6 fresh symbols beyond the 50 to draw replacements from.
    pool = _pool(56)
    due = _NOW + timedelta(days=31)
    res = us.advance(state, pool[:50], pool, now=due, size=50)
    assert res.decision is not None and res.decision.performed is True
    assert len(res.symbols) == 50
    assert set(res.decision.removed) == set(frozen[45:])  # the 5 worst
    assert set(res.decision.added).issubset(set(pool[50:]))  # drawn from the fresh tail
    assert set(res.decision.added).isdisjoint(set(frozen))  # genuinely new symbols
    assert res.state.rotations == 1
    assert res.state.last_rotated_at == due
    assert len(res.state.history) == 2  # appended the post-rotation snapshot


def test_rotation_not_due_one_day_before_period() -> None:
    frozen = _pool(50)
    state = us.UniverseState(symbols=frozen, last_rotated_at=_NOW, updated_at=_NOW)
    res = us.advance(state, frozen, _pool(56), now=_NOW + timedelta(days=29), size=50)
    assert res.decision is None  # 29 < 30 days


# --- persistence -------------------------------------------------------------


def test_state_round_trips_through_disk(tmp_path) -> None:
    state = us.UniverseState(
        symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        last_rotated_at=_NOW,
        updated_at=_NOW + timedelta(days=1),
        history=[UniverseSnapshot(_NOW, ("BTCUSDT", "ETHUSDT", "SOLUSDT"))],
        activity={
            "SOLUSDT": SymbolActivity("SOLUSDT", liquidity_score=0.7, trade_count=12, net_r=3.4),
        },
        rotations=2,
    )
    path = us.state_path(tmp_path)
    us.save_state(path, state)
    loaded = us.load_state(path)
    assert loaded is not None
    assert loaded.to_dict() == state.to_dict()


def test_load_state_missing_file_returns_none(tmp_path) -> None:
    assert us.load_state(us.state_path(tmp_path)) is None


def test_load_state_corrupt_file_returns_none(tmp_path) -> None:
    path = us.state_path(tmp_path)
    path.write_text("{not json")
    assert us.load_state(path) is None
