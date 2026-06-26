"""Persisted canonical universe + the seed/carry/rotate state machine across runs.

The universe is decided once and then **frozen** (see :mod:`universe_policy`): re-running the
workflow over the same or a later window must reuse the same 50 symbols, not re-pick a fresh top-50
every time. This module holds that frozen set in a single shared file (``universe_state.json`` at
the research-runs root, NOT inside a per-run dir) together with the membership history and the
latest per-symbol activity, and applies the **monthly rotation** ([[universe-rotation]]) as the one
sanctioned exception.

:func:`advance` is the pure decision (no I/O): given the stored state, the fresh-eligible top-N and
the ranked eligible pool for this run, it returns the universe to use plus an updated state -

* **no state yet** -> seed: freeze this run's fresh top-N (first run defines the universe);
* **state, rotation not due** -> carry the frozen set forward, re-validated against current
  eligibility (drop anything no longer eligible, backfill from the ranked pool);
* **state, rotation due** -> drop the bottom 5 / add 5 fresh (cooldown-aware), then backfill.

Per-symbol activity (liquidity / trade count / realised R) is written back by the candidate step via
:func:`record_activity`, so the *next* run's rotation ranks removals on real evidence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.research.universe_policy import MARKET_CONTEXT_SYMBOLS
from crypto_trading_bot.research.universe_rotation import (
    DEFAULT_REENTRY_COOLDOWN_DAYS,
    DEFAULT_ROTATION_PERIOD_DAYS,
    DEFAULT_ROTATION_SIZE,
    RotationCandidate,
    RotationDecision,
    SymbolActivity,
    UniverseSnapshot,
    is_due_for_rotation,
    rotate_universe,
)

logger = get_logger(__name__)

STATE_FILENAME = "universe_state.json"


@dataclass
class UniverseState:
    """The frozen canonical universe + its membership history and latest per-symbol activity."""

    symbols: list[str]
    last_rotated_at: datetime | None
    updated_at: datetime
    history: list[UniverseSnapshot] = field(default_factory=list)
    activity: dict[str, SymbolActivity] = field(default_factory=dict)
    rotations: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "symbols": list(self.symbols),
            "last_rotated_at": self.last_rotated_at.isoformat() if self.last_rotated_at else None,
            "updated_at": self.updated_at.isoformat(),
            "rotations": self.rotations,
            "history": [
                {"effective_at": s.effective_at.isoformat(), "symbols": list(s.symbols)}
                for s in self.history
            ],
            "activity": {
                a.symbol: {
                    "liquidity_score": a.liquidity_score,
                    "trade_count": a.trade_count,
                    "net_r": a.net_r,
                }
                for a in self.activity.values()
            },
        }

    @staticmethod
    def from_dict(data: dict[str, object]) -> UniverseState:
        last = data.get("last_rotated_at")
        history: list[UniverseSnapshot] = []
        for raw in _as_list(data.get("history")):
            if not isinstance(raw, dict):
                continue
            history.append(
                UniverseSnapshot(
                    effective_at=datetime.fromisoformat(str(raw["effective_at"])),
                    symbols=tuple(str(x) for x in _as_list(raw.get("symbols"))),
                )
            )
        activity_raw = data.get("activity")
        activity: dict[str, SymbolActivity] = {}
        if isinstance(activity_raw, dict):
            for sym, a in activity_raw.items():
                a = a if isinstance(a, dict) else {}
                activity[str(sym)] = SymbolActivity(
                    symbol=str(sym),
                    liquidity_score=float(a.get("liquidity_score", 0.0)),
                    trade_count=int(a.get("trade_count", 0)),
                    net_r=float(a.get("net_r", 0.0)),
                )
        return UniverseState(
            symbols=[str(x) for x in _as_list(data.get("symbols"))],
            last_rotated_at=datetime.fromisoformat(str(last)) if last else None,
            updated_at=datetime.fromisoformat(str(data["updated_at"])),
            history=history,
            activity=activity,
            rotations=int(_as_int(data.get("rotations"))),
        )


@dataclass(frozen=True)
class AdvanceResult:
    """Outcome of :func:`advance`: the universe to use, the rotation (if any), and the new state."""

    symbols: list[str]
    state: UniverseState
    decision: RotationDecision | None
    seeded: bool


def state_path(artifacts_root: Path) -> Path:
    return artifacts_root / STATE_FILENAME


def load_state(path: Path) -> UniverseState | None:
    if not path.is_file():
        return None
    try:
        return UniverseState.from_dict(json.loads(path.read_text()))
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        logger.warning("universe_state_load_failed", path=str(path), error=str(exc))
        return None


def save_state(path: Path, state: UniverseState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state.to_dict(), indent=2, sort_keys=True) + "\n")


def advance(
    state: UniverseState | None,
    fresh_top: list[str],
    pool: list[str],
    *,
    now: datetime,
    size: int,
    rotation_size: int = DEFAULT_ROTATION_SIZE,
    period_days: int = DEFAULT_ROTATION_PERIOD_DAYS,
    cooldown_days: int = DEFAULT_REENTRY_COOLDOWN_DAYS,
    protected: tuple[str, ...] = MARKET_CONTEXT_SYMBOLS,
) -> AdvanceResult:
    """Pure seed / carry-forward / rotate decision. ``pool`` is the ranked eligible list (best 1st).

    ``fresh_top`` is this run's freshly-selected top-``size`` (used only to seed the universe).
    Returns the universe to use plus the updated state to persist.
    """
    if state is None:
        seeded = UniverseState(
            symbols=list(fresh_top),
            last_rotated_at=now,
            updated_at=now,
            history=[UniverseSnapshot(effective_at=now, symbols=tuple(fresh_top))],
            activity={},
            rotations=0,
        )
        return AdvanceResult(symbols=list(fresh_top), state=seeded, decision=None, seeded=True)

    eligible = set(pool)
    # Re-validate the frozen set against current eligibility (a member could have been delisted or
    # fallen below the listing-age/quality bar) and backfill from the ranked pool to keep size.
    carried = _backfill([s for s in state.symbols if s in eligible], pool, size)

    if not is_due_for_rotation(state.last_rotated_at, now, period_days=period_days):
        new_state = replace(state, symbols=carried, updated_at=now)
        return AdvanceResult(symbols=carried, state=new_state, decision=None, seeded=False)

    candidates = _candidate_pool(pool, exclude=set(carried))
    decision = rotate_universe(
        carried,
        list(state.activity.values()),
        candidates,
        state.history,
        now=now,
        rotation_size=rotation_size,
        cooldown_days=cooldown_days,
        protected=protected,
    )
    rotated = _backfill(decision.new_symbols, pool, size)
    new_state = replace(
        state,
        symbols=rotated,
        last_rotated_at=now,
        updated_at=now,
        history=[*state.history, UniverseSnapshot(effective_at=now, symbols=tuple(rotated))],
        rotations=state.rotations + 1,
    )
    return AdvanceResult(symbols=rotated, state=new_state, decision=decision, seeded=False)


def record_activity(
    state: UniverseState, activity: list[SymbolActivity], *, updated_at: datetime
) -> UniverseState:
    """Replace the stored per-symbol activity (the next rotation ranks removals on this)."""
    return replace(
        state, activity={a.symbol: a for a in activity}, updated_at=updated_at
    )


# --------------------------------------------------------------------- internals
def _candidate_pool(pool: list[str], *, exclude: set[str]) -> list[RotationCandidate]:
    """Ranked eligible symbols not already in the universe, scored by pool position (best = 1.0)."""
    n = len(pool)
    out: list[RotationCandidate] = []
    for idx, sym in enumerate(pool):
        if sym in exclude:
            continue
        score = 1.0 - (idx / n) if n > 1 else 1.0
        out.append(RotationCandidate(symbol=sym, liquidity_score=score))
    return out


def _backfill(symbols: list[str], pool: list[str], size: int) -> list[str]:
    """Trim/pad ``symbols`` to exactly ``size`` using the ranked ``pool`` (preserving order)."""
    seen = set(symbols)
    out = list(symbols)
    for sym in pool:
        if len(out) >= size:
            break
        if sym not in seen:
            out.append(sym)
            seen.add(sym)
    return out[:size]


def _as_list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _as_int(value: object) -> int:
    return value if isinstance(value, int) else 0
