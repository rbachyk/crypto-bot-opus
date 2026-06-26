"""Monthly universe rotation: ranking, cooldown, size invariance, determinism."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from crypto_trading_bot.research import universe_rotation as rot
from crypto_trading_bot.research.universe_rotation import (
    RotationCandidate,
    SymbolActivity,
    UniverseSnapshot,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2024, 6, 1, tzinfo=UTC)


def _members(n: int) -> list[str]:
    return [f"SYM{i:02d}USDT" for i in range(n)]


# --- scheduling --------------------------------------------------------------


def test_due_when_never_rotated() -> None:
    assert rot.is_due_for_rotation(None, _NOW) is True


def test_not_due_before_period() -> None:
    last = _NOW - timedelta(days=20)
    assert rot.is_due_for_rotation(last, _NOW, period_days=30) is False


def test_due_after_period() -> None:
    last = _NOW - timedelta(days=31)
    assert rot.is_due_for_rotation(last, _NOW, period_days=30) is True


# --- removal ranking ---------------------------------------------------------


def test_rank_removes_low_liquidity_low_activity_low_perf_first() -> None:
    activity = [
        SymbolActivity("GOODUSDT", liquidity_score=0.9, trade_count=40, net_r=10.0),
        SymbolActivity("MIDUSDT", liquidity_score=0.5, trade_count=15, net_r=1.0),
        SymbolActivity("BADUSDT", liquidity_score=0.1, trade_count=1, net_r=-5.0),
    ]
    ranked = rot.rank_for_removal(activity)
    # Worst keep-score (first to remove) is the illiquid, barely-traded, losing symbol.
    assert ranked[0][0] == "BADUSDT"
    assert ranked[-1][0] == "GOODUSDT"
    # Keep-scores are ascending.
    assert ranked[0][1] <= ranked[1][1] <= ranked[2][1]


def test_member_without_activity_record_treated_as_zero() -> None:
    # A current member with no activity row is zero-everything -> a prime removal target.
    current = ["AUSDT", "BUSDT", "GHOSTUSDT"]
    activity = [
        SymbolActivity("AUSDT", liquidity_score=0.8, trade_count=20, net_r=5.0),
        SymbolActivity("BUSDT", liquidity_score=0.7, trade_count=10, net_r=2.0),
    ]
    candidates = [RotationCandidate("NEWUSDT", liquidity_score=0.9)]
    dec = rot.rotate_universe(current, activity, candidates, [], now=_NOW, rotation_size=1)
    assert dec.removed == ["GHOSTUSDT"]


# --- full rotation: size invariance + cooldown -------------------------------


def test_rotation_preserves_size_and_swaps_bottom_five() -> None:
    current = _members(50)
    # Make the last 5 the worst on every axis.
    activity = []
    for i, sym in enumerate(current):
        bad = i >= 45
        activity.append(
            SymbolActivity(
                sym,
                liquidity_score=0.1 if bad else 0.9,
                trade_count=0 if bad else 30,
                net_r=-3.0 if bad else 4.0,
            )
        )
    candidates = [
        RotationCandidate(f"NEW{i}USDT", liquidity_score=0.5 + i * 0.01) for i in range(8)
    ]
    dec = rot.rotate_universe(current, activity, candidates, [], now=_NOW)
    assert dec.performed is True
    assert len(dec.new_symbols) == 50  # size preserved exactly
    assert len(dec.removed) == 5 and len(dec.added) == 5
    assert set(dec.removed) == set(current[45:])
    # Highest-liquidity fresh candidates were chosen.
    assert dec.added == sorted(["NEW7USDT", "NEW6USDT", "NEW5USDT", "NEW4USDT", "NEW3USDT"])
    assert set(dec.new_symbols) == (set(current) - set(dec.removed)) | set(dec.added)


def test_cooldown_blocks_recently_dropped_symbols() -> None:
    current = ["AUSDT", "BUSDT", "CUSDT"]
    activity = [SymbolActivity(s, liquidity_score=0.1 * (i + 1)) for i, s in enumerate(current)]
    # RECENTUSDT was in the universe 30 days ago -> still in cooldown; OLDUSDT 200 days ago -> free.
    history = [
        UniverseSnapshot(_NOW - timedelta(days=30), ("RECENTUSDT",)),
        UniverseSnapshot(_NOW - timedelta(days=200), ("OLDUSDT",)),
    ]
    candidates = [
        RotationCandidate("RECENTUSDT", liquidity_score=0.99),  # most liquid but blocked
        RotationCandidate("OLDUSDT", liquidity_score=0.50),
    ]
    dec = rot.rotate_universe(
        current, activity, candidates, history, now=_NOW, rotation_size=1, cooldown_days=75
    )
    assert dec.added == ["OLDUSDT"]
    assert "RECENTUSDT" in dec.candidates_excluded_cooldown


def test_protected_context_symbols_never_removed() -> None:
    current = ["BTCUSDT", "ETHUSDT", "AUSDT", "BUSDT"]
    # BTC/ETH have the worst stats but must be protected.
    activity = [
        SymbolActivity("BTCUSDT", liquidity_score=0.0, trade_count=0, net_r=-9.0),
        SymbolActivity("ETHUSDT", liquidity_score=0.0, trade_count=0, net_r=-9.0),
        SymbolActivity("AUSDT", liquidity_score=0.9, trade_count=20, net_r=5.0),
        SymbolActivity("BUSDT", liquidity_score=0.1, trade_count=1, net_r=-1.0),
    ]
    candidates = [RotationCandidate("NEWUSDT", liquidity_score=0.8)]
    dec = rot.rotate_universe(current, activity, candidates, [], now=_NOW, rotation_size=1)
    assert "BTCUSDT" not in dec.removed and "ETHUSDT" not in dec.removed
    assert dec.removed == ["BUSDT"]  # worst non-protected member


def test_thin_candidate_pool_shrinks_rotation_not_universe() -> None:
    current = _members(10)
    activity = [SymbolActivity(s, liquidity_score=i * 0.1) for i, s in enumerate(current)]
    candidates = [RotationCandidate("NEWUSDT", liquidity_score=0.9)]  # only 1 fresh symbol
    dec = rot.rotate_universe(current, activity, candidates, [], now=_NOW, rotation_size=5)
    assert len(dec.removed) == 1 and len(dec.added) == 1  # limited by candidate pool
    assert len(dec.new_symbols) == 10  # size preserved
    assert dec.reason == "partial_rotation_thin_candidate_pool"


def test_no_candidates_is_a_noop() -> None:
    current = _members(5)
    activity = [SymbolActivity(s) for s in current]
    history = [UniverseSnapshot(_NOW, ("FRESHUSDT",))]
    candidates = [RotationCandidate("FRESHUSDT", liquidity_score=0.9)]  # blocked by cooldown
    dec = rot.rotate_universe(current, activity, candidates, history, now=_NOW)
    assert dec.performed is False
    assert dec.new_symbols == current
    assert dec.reason == "no_eligible_candidates_after_cooldown"


def test_rotation_is_deterministic() -> None:
    current = _members(20)
    activity = [
        SymbolActivity(s, liquidity_score=(i % 7) * 0.1, trade_count=i)
        for i, s in enumerate(current)
    ]
    candidates = [RotationCandidate(f"N{i}USDT", liquidity_score=0.5) for i in range(6)]
    a = rot.rotate_universe(current, activity, candidates, [], now=_NOW)
    b = rot.rotate_universe(current, activity, candidates, [], now=_NOW)
    assert a.to_dict() == b.to_dict()
    # Ties on equal-liquidity candidates resolve by symbol ascending.
    assert a.added == sorted(a.added)
