"""Monthly universe rotation (refresh the frozen 50 without churning daily).

The universe is otherwise a **frozen, versioned** 50-symbol set (see :mod:`universe_policy`): it is
decided once and never re-selected day to day. That is correct for stability, but over months the
mix drifts - some members go illiquid or simply never produce a tradeable setup, while fresh,
now-liquid symbols sit outside. Rotation reconciles the two: **once per month** drop the bottom 5
current members (ranked on liquidity + trade activity + realised performance) and bring in 5 fresh
symbols that have NOT been in the universe for the last few months (a re-entry cooldown so we don't
thrash the same names in and out).

Invariants:

* The universe size is preserved exactly - we add exactly as many as we remove (fewer only if the
  candidate pool is too small to refill, never growing the set).
* Market-context symbols (BTC/ETH) are never rotated out.
* Deterministic: ties break on symbol ascending; same inputs -> same decision.

Everything here is a pure function over already-computed stats (liquidity, trades, performance) plus
a membership history. No network, no exchange access, no candle reloading.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from crypto_trading_bot.research.universe_policy import MARKET_CONTEXT_SYMBOLS

# Defaults (a calendar month between rotations; ~2.5 months of re-entry cooldown).
DEFAULT_ROTATION_SIZE = 5
DEFAULT_ROTATION_PERIOD_DAYS = 30
DEFAULT_REENTRY_COOLDOWN_DAYS = 75

# Composite keep-score weights (sum to 1.0). Liquidity carries the most weight - an illiquid member
# is the clearest "remove" signal; trade activity and realised edge refine the ordering.
_W_LIQUIDITY = 0.40
_W_ACTIVITY = 0.30
_W_PERFORMANCE = 0.30


@dataclass(frozen=True)
class SymbolActivity:
    """Per-current-member stats over the evaluation window, used to rank removal candidates.

    * ``liquidity_score`` - higher is more liquid (e.g. the ``liquidity_score`` from
      :mod:`universe_policy`, or any monotonic liquidity measure).
    * ``trade_count`` - executed/paper trades the symbol produced in the window (0 = never traded).
    * ``net_r`` - cumulative realised R after costs (``expectancy_r * trade_count``); 0 if untraded.
    """

    symbol: str
    liquidity_score: float = 0.0
    trade_count: int = 0
    net_r: float = 0.0


@dataclass(frozen=True)
class RotationCandidate:
    """A symbol eligible to enter the universe, with the liquidity used to rank the incomers."""

    symbol: str
    liquidity_score: float = 0.0


@dataclass(frozen=True)
class UniverseSnapshot:
    """One historical universe membership, used to enforce the re-entry cooldown."""

    effective_at: datetime
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class RotationDecision:
    """The outcome of a rotation evaluation (serializable artifact)."""

    rotated_at: str
    performed: bool
    reason: str
    previous_symbols: list[str]
    new_symbols: list[str]
    removed: list[str]
    added: list[str]
    rotation_size: int
    cooldown_days: int
    removal_ranking: list[dict[str, object]] = field(default_factory=list)
    candidates_considered: list[str] = field(default_factory=list)
    candidates_excluded_cooldown: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "rotated_at": self.rotated_at,
            "performed": self.performed,
            "reason": self.reason,
            "previous_symbols": self.previous_symbols,
            "new_symbols": self.new_symbols,
            "removed": self.removed,
            "added": self.added,
            "rotation_size": self.rotation_size,
            "cooldown_days": self.cooldown_days,
            "removal_ranking": self.removal_ranking,
            "candidates_considered": self.candidates_considered,
            "candidates_excluded_cooldown": self.candidates_excluded_cooldown,
        }


def is_due_for_rotation(
    last_rotated_at: datetime | None,
    now: datetime,
    *,
    period_days: int = DEFAULT_ROTATION_PERIOD_DAYS,
) -> bool:
    """True when at least ``period_days`` elapsed since the last rotation (or never rotated)."""
    if last_rotated_at is None:
        return True
    return now - last_rotated_at >= timedelta(days=period_days)


def recently_active_symbols(
    history: Sequence[UniverseSnapshot], now: datetime, *, cooldown_days: int
) -> set[str]:
    """Symbols that were in the universe within the last ``cooldown_days`` (the re-entry block)."""
    cutoff = now - timedelta(days=cooldown_days)
    active: set[str] = set()
    for snap in history:
        if snap.effective_at >= cutoff:
            active.update(snap.symbols)
    return active


def rank_for_removal(activity: Sequence[SymbolActivity]) -> list[tuple[str, float]]:
    """Rank current members by composite keep-score ascending (worst-to-keep first).

    Each of liquidity / trade activity / performance is percentile-ranked across the members to a
    common ``[0, 1]`` scale, then blended (see the ``_W_*`` weights). The lowest composite scores
    are the first to rotate out. Returns ``(symbol, keep_score)`` sorted ascending, ties by symbol.
    """
    liq_rank = _percentile_rank({a.symbol: a.liquidity_score for a in activity})
    act_rank = _percentile_rank({a.symbol: float(a.trade_count) for a in activity})
    perf_rank = _percentile_rank({a.symbol: a.net_r for a in activity})
    scored: list[tuple[str, float]] = []
    for a in activity:
        keep = (
            _W_LIQUIDITY * liq_rank[a.symbol]
            + _W_ACTIVITY * act_rank[a.symbol]
            + _W_PERFORMANCE * perf_rank[a.symbol]
        )
        scored.append((a.symbol, keep))
    scored.sort(key=lambda t: (t[1], t[0]))
    return scored


def rotate_universe(
    current_symbols: Sequence[str],
    activity: Sequence[SymbolActivity],
    candidates: Sequence[RotationCandidate],
    history: Sequence[UniverseSnapshot],
    *,
    now: datetime,
    rotation_size: int = DEFAULT_ROTATION_SIZE,
    cooldown_days: int = DEFAULT_REENTRY_COOLDOWN_DAYS,
    protected: Sequence[str] = MARKET_CONTEXT_SYMBOLS,
) -> RotationDecision:
    """Drop the bottom ``rotation_size`` members and refill with the most-liquid fresh candidates.

    The universe size is preserved: we remove exactly as many as we can refill (so a thin candidate
    pool shrinks the rotation rather than the universe). Protected symbols (BTC/ETH) are never
    removed. ``activity`` need not cover every current symbol - a member with no activity record is
    treated as zero-everything (a strong removal signal: illiquid and never traded).
    """
    current = list(dict.fromkeys(current_symbols))  # de-dupe, preserve order
    protected_set = set(protected)
    by_symbol = {a.symbol: a for a in activity}
    removable_activity = [
        by_symbol.get(s, SymbolActivity(symbol=s)) for s in current if s not in protected_set
    ]
    ranking = rank_for_removal(removable_activity)

    blocked = recently_active_symbols(history, now, cooldown_days=cooldown_days)
    current_set = set(current)
    fresh = [c for c in candidates if c.symbol not in current_set and c.symbol not in blocked]
    fresh.sort(key=lambda c: (-c.liquidity_score, c.symbol))
    excluded_cooldown = sorted(
        c.symbol for c in candidates
        if c.symbol not in current_set and c.symbol in blocked
    )

    n = min(rotation_size, len(ranking), len(fresh))
    removed = sorted(sym for sym, _ in ranking[:n])
    added = sorted(c.symbol for c in fresh[:n])
    new_symbols = [s for s in current if s not in set(removed)] + added

    performed = n > 0
    reason = _rotation_reason(n, rotation_size, ranking, fresh)
    return RotationDecision(
        rotated_at=now.isoformat(),
        performed=performed,
        reason=reason,
        previous_symbols=current,
        new_symbols=new_symbols if performed else current,
        removed=removed,
        added=added,
        rotation_size=rotation_size,
        cooldown_days=cooldown_days,
        removal_ranking=[
            {"symbol": sym, "keep_score": round(score, 6)} for sym, score in ranking
        ],
        candidates_considered=[c.symbol for c in fresh],
        candidates_excluded_cooldown=excluded_cooldown,
    )


# --------------------------------------------------------------------- internals
def _rotation_reason(
    n: int, rotation_size: int, ranking: Sequence[object], fresh: Sequence[object]
) -> str:
    if n == 0:
        if not ranking:
            return "no_removable_members"
        if not fresh:
            return "no_eligible_candidates_after_cooldown"
        return "nothing_to_rotate"
    if n < rotation_size:
        return "partial_rotation_thin_candidate_pool"
    return "rotated"


def _percentile_rank(values: dict[str, float]) -> dict[str, float]:
    """Percentile rank in ``[0, 1]``; the largest value scores 1.0 (ties share the higher rank)."""
    n = len(values)
    if n <= 1:
        return {k: 1.0 for k in values}
    ordered = sorted(values.values())
    return {
        sym: sum(1 for x in ordered if x <= v) / n for sym, v in values.items()
    }
