"""Daily universe health check (P2K §8).

The selected 50 are **frozen** by :mod:`crypto_trading_bot.research.universe_policy`. This module
never re-selects them - daily/intraday it only marks each symbol's *health* so the trader can stop
opening new positions in a degrading symbol while still managing the ones already open. Health never
force-closes a position; only the deterministic risk/emergency layer may do that.

Health states (worsening):

* ``healthy``                     - trade normally.
* ``degraded``                    - new entries still allowed; watch it (low/medium severity).
* ``disabled_for_new_entries``    - no new entries; existing positions managed normally.
* ``disabled_for_all_entries``    - no new entries and no adds; existing positions still managed
  (exit only) - the universe membership is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum


class HealthState(StrEnum):
    healthy = "healthy"
    degraded = "degraded"
    disabled_for_new_entries = "disabled_for_new_entries"
    disabled_for_all_entries = "disabled_for_all_entries"


@dataclass(frozen=True)
class HealthThresholds:
    """Deterministic cut-offs (P2K §8 inputs). Conservative defaults; no PnL tuning."""

    extreme_liquidity_drop_ratio: float = 0.20  # 24h vol below 20% of baseline -> stop new entries
    degraded_liquidity_drop_ratio: float = 0.50  # below 50% of baseline -> degraded
    max_recent_missing_candle_pct: float = 0.05  # >5% missing recent 1m bars -> degraded
    max_spread_proxy: float = 0.02  # spread proxy above this -> degraded


_DEFAULT_THRESHOLDS = HealthThresholds()


@dataclass(frozen=True)
class SymbolHealthInput:
    """Live signals for one frozen-universe symbol (all derivable from public data / own state)."""

    symbol: str
    quote_volume_24h: Decimal = Decimal(0)
    baseline_median_daily_quote_volume: Decimal = Decimal(0)
    trading_active: bool = True
    recent_missing_candle_pct: float = 0.0
    spread_proxy: float | None = None
    stale_data: bool = False


@dataclass(frozen=True)
class SymbolHealth:
    symbol: str
    state: HealthState
    reasons: list[str]
    allows_new_entries: bool
    allows_existing_management: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol, "state": self.state.value, "reasons": self.reasons,
            "allows_new_entries": self.allows_new_entries,
            "allows_existing_management": self.allows_existing_management,
        }


@dataclass
class UniverseHealthReport:
    """Per-symbol health for a frozen universe. ``symbols`` mirrors it - never re-selected here."""

    universe_id: str
    created_at: str
    symbols: list[str]
    health: list[SymbolHealth]

    @property
    def disabled_for_new_entries(self) -> list[str]:
        return [h.symbol for h in self.health if not h.allows_new_entries]

    def to_dict(self) -> dict[str, object]:
        counts: dict[str, int] = {}
        for h in self.health:
            counts[h.state.value] = counts.get(h.state.value, 0) + 1
        return {
            "universe_id": self.universe_id,
            "created_at": self.created_at,
            "symbols": self.symbols,
            "symbol_count": len(self.symbols),
            "state_counts": counts,
            "disabled_for_new_entries": self.disabled_for_new_entries,
            "health": [h.to_dict() for h in self.health],
        }


def evaluate_symbol_health(
    inp: SymbolHealthInput, *, thresholds: HealthThresholds | None = None
) -> SymbolHealth:
    """Classify one symbol. Never force-closes: existing-position management stays allowed."""
    thresholds = thresholds or _DEFAULT_THRESHOLDS
    reasons: list[str] = []
    state = HealthState.healthy

    if not inp.trading_active:
        return SymbolHealth(
            inp.symbol, HealthState.disabled_for_all_entries, ["not_trading"],
            allows_new_entries=False, allows_existing_management=True,
        )

    drop_ratio = _drop_ratio(inp)
    if inp.stale_data:
        reasons.append("stale_data")
        state = HealthState.disabled_for_new_entries
    if drop_ratio is not None and drop_ratio < thresholds.extreme_liquidity_drop_ratio:
        reasons.append("extreme_liquidity_drop")
        state = HealthState.disabled_for_new_entries

    # Softer signals only degrade (new entries still allowed) unless something above already
    # disabled new entries.
    if drop_ratio is not None and drop_ratio < thresholds.degraded_liquidity_drop_ratio:
        reasons.append("liquidity_drop")
        state = _worsen(state, HealthState.degraded)
    if inp.recent_missing_candle_pct > thresholds.max_recent_missing_candle_pct:
        reasons.append("missing_candles")
        state = _worsen(state, HealthState.degraded)
    if inp.spread_proxy is not None and inp.spread_proxy > thresholds.max_spread_proxy:
        reasons.append("wide_spread")
        state = _worsen(state, HealthState.degraded)

    allows_new = state in (HealthState.healthy, HealthState.degraded)
    return SymbolHealth(
        inp.symbol, state, reasons,
        allows_new_entries=allows_new, allows_existing_management=True,
    )


def evaluate_universe_health(
    *,
    universe_id: str,
    symbols: list[str],
    inputs: list[SymbolHealthInput],
    thresholds: HealthThresholds | None = None,
    now: datetime | None = None,
) -> UniverseHealthReport:
    """Daily health for a frozen universe. The selected ``symbols`` are never changed here."""
    resolved = thresholds or _DEFAULT_THRESHOLDS
    by_symbol = {i.symbol: i for i in inputs}
    health = [
        evaluate_symbol_health(
            by_symbol.get(sym, SymbolHealthInput(symbol=sym)), thresholds=resolved
        )
        for sym in symbols
    ]
    return UniverseHealthReport(
        universe_id=universe_id, created_at=(now or datetime.now(UTC)).isoformat(),
        symbols=list(symbols), health=health,
    )


_SEVERITY = {
    HealthState.healthy: 0, HealthState.degraded: 1,
    HealthState.disabled_for_new_entries: 2, HealthState.disabled_for_all_entries: 3,
}


def _worsen(current: HealthState, candidate: HealthState) -> HealthState:
    return current if _SEVERITY[current] >= _SEVERITY[candidate] else candidate


def _drop_ratio(inp: SymbolHealthInput) -> float | None:
    base = inp.baseline_median_daily_quote_volume
    if base <= 0:
        return None
    return float(inp.quote_volume_24h / base)


__all__ = [
    "HealthState", "HealthThresholds", "SymbolHealth", "SymbolHealthInput",
    "UniverseHealthReport", "evaluate_symbol_health", "evaluate_universe_health",
]
