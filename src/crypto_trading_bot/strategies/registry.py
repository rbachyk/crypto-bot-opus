"""Strategy registry + metadata (Phase 14).

The registry is the single source of truth for *which* strategies exist and *whether*
each may run — by validation status, trading mode, market regime, and symbol. It holds
metadata only; it never evaluates signals, sizes risk, places orders, or contacts an
exchange. The :mod:`crypto_trading_bot.strategies.router` consumes it to make an
explainable, deterministic selection.

Safety posture: strategies are **backtest-only by default**. Reaching ``bybit_demo`` or
``live_mainnet`` requires an explicit ``approved_for_demo`` / ``approved_for_mainnet``
validation status *and* the strategy's own ``enabled_for_live`` flag — so no strategy is
selectable for demo/live just because it is registered.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.strategies.base import Strategy


class ValidationStatus(StrEnum):
    """Where a strategy sits on the path from idea to live capital."""

    planned = "planned"
    implemented = "implemented"
    backtest_only = "backtest_only"
    paper_candidate = "paper_candidate"
    shadow_candidate = "shadow_candidate"
    demo_candidate = "demo_candidate"
    approved_for_demo = "approved_for_demo"
    approved_for_mainnet = "approved_for_mainnet"
    disabled = "disabled"
    rejected = "rejected"


# Validation status -> the trading modes it MAY run in. Conservative by construction:
# demo/live require an explicit ``approved_*`` status, and ``demo_candidate`` is still
# NOT allowed in ``bybit_demo`` (it is a candidate *for* demo, not yet approved).
_MODE_POLICY: dict[ValidationStatus, frozenset[TradingMode]] = {
    ValidationStatus.planned: frozenset(),
    ValidationStatus.implemented: frozenset({TradingMode.backtest}),
    ValidationStatus.backtest_only: frozenset({TradingMode.backtest}),
    ValidationStatus.paper_candidate: frozenset({TradingMode.backtest, TradingMode.paper}),
    ValidationStatus.shadow_candidate: frozenset(
        {TradingMode.backtest, TradingMode.paper, TradingMode.shadow}
    ),
    ValidationStatus.demo_candidate: frozenset(
        {TradingMode.backtest, TradingMode.paper, TradingMode.shadow}
    ),
    ValidationStatus.approved_for_demo: frozenset(
        {TradingMode.backtest, TradingMode.paper, TradingMode.shadow, TradingMode.bybit_demo}
    ),
    ValidationStatus.approved_for_mainnet: frozenset(
        {
            TradingMode.backtest,
            TradingMode.paper,
            TradingMode.shadow,
            TradingMode.bybit_demo,
            TradingMode.live_mainnet,
        }
    ),
    ValidationStatus.disabled: frozenset(),
    ValidationStatus.rejected: frozenset(),
}

# Modes that touch (demo or real) exchange execution — these additionally require the
# strategy's own ``enabled_for_live`` flag, never just registry metadata.
_EXECUTION_MODES = frozenset({TradingMode.bybit_demo, TradingMode.live_mainnet})


def modes_for_status(status: ValidationStatus) -> frozenset[TradingMode]:
    """The trading modes a validation status permits (before per-entry overrides)."""
    return _MODE_POLICY[status]


@dataclass(frozen=True)
class StrategyEntry:
    """A strategy plus the metadata that governs whether it may run."""

    strategy: Strategy
    validation_status: ValidationStatus = ValidationStatus.backtest_only
    enabled: bool = True
    # Empty ``allowed_regimes`` means regime-agnostic (eligible in any *tradeable*
    # regime). No-trade regimes always block selection regardless.
    allowed_regimes: frozenset[str] = frozenset()
    symbols: frozenset[str] = frozenset()  # empty => any symbol
    priority: int = 0  # higher wins when several strategies are eligible
    is_champion: bool = False
    is_challenger: bool = False
    disabled_reason: str | None = None
    promotion_blocked_reason: str | None = None
    notes: str = ""
    # Optional explicit override; the effective modes are the intersection with the
    # validation-status policy (an override can only ever *restrict*, never widen).
    approved_trading_modes: frozenset[TradingMode] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def name(self) -> str:
        return self.strategy.name

    @property
    def version(self) -> str:
        return self.strategy.version

    @property
    def config_version(self) -> str:
        return self.strategy.config_hash()

    @property
    def blocked_regimes(self) -> frozenset[str]:
        """Explicit blocked set is the complement of ``allowed_regimes`` (when set)."""
        if not self.allowed_regimes:
            return frozenset()
        from crypto_trading_bot.domain.enums import MarketRegime

        return frozenset(r.value for r in MarketRegime if r.value not in self.allowed_regimes)

    def effective_modes(self) -> frozenset[TradingMode]:
        """Modes this entry may actually run in (status policy ∩ optional override)."""
        base = modes_for_status(self.validation_status)
        if self.approved_trading_modes is not None:
            return base & self.approved_trading_modes
        return base

    def supports_symbol(self, symbol: str) -> bool:
        return not self.symbols or symbol in self.symbols

    def allows_regime(self, regime: str) -> bool:
        return not self.allowed_regimes or regime in self.allowed_regimes

    def requires_live_flag(self, mode: TradingMode) -> bool:
        return mode in _EXECUTION_MODES

    def metadata(self) -> dict[str, Any]:
        """Inspectable, JSON-safe metadata (for the dashboard / structured logs)."""
        return {
            "name": self.name,
            "version": self.version,
            "config_version": self.config_version,
            "enabled": self.enabled,
            "enabled_for_live": self.strategy.enabled_for_live,
            "validation_status": self.validation_status.value,
            "allowed_regimes": sorted(self.allowed_regimes),
            "allowed_trading_modes": sorted(m.value for m in self.effective_modes()),
            "symbols": sorted(self.symbols),
            "priority": self.priority,
            "is_champion": self.is_champion,
            "is_challenger": self.is_challenger,
            "disabled_reason": self.disabled_reason,
            "promotion_blocked_reason": self.promotion_blocked_reason,
            "notes": self.notes,
            "created_at": self.created_at.isoformat(),
        }


class StrategyRegistry:
    """An ordered collection of :class:`StrategyEntry`, keyed by strategy name."""

    def __init__(self, entries: Iterable[StrategyEntry] | None = None) -> None:
        self._entries: dict[str, StrategyEntry] = {}
        for entry in entries or ():
            self.register(entry)

    def register(self, entry: StrategyEntry) -> StrategyEntry:
        if entry.name in self._entries:
            raise ValueError(f"strategy already registered: {entry.name}")
        self._entries[entry.name] = entry
        return entry

    def get(self, name: str) -> StrategyEntry | None:
        return self._entries.get(name)

    def all(self) -> list[StrategyEntry]:
        """Entries sorted by name — a stable order for deterministic routing/reporting."""
        return [self._entries[name] for name in sorted(self._entries)]

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, name: object) -> bool:
        return name in self._entries


def build_default_registry() -> StrategyRegistry:
    """The default Opus registry: the baseline + the two Phase 12/13 candidates.

    All are **backtest-only** (so none is selectable for paper/shadow/demo/live). Regime
    eligibility mirrors each strategy's own contract; the router is a coarse gate and the
    strategy enforces the fine-grained side/regime pairing internally.
    """
    # Imported lazily to avoid any import cycle and keep this module metadata-only.
    from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
    from crypto_trading_bot.strategies.mean_reversion import RangeMeanReversionVWAPStrategy
    from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
    from crypto_trading_bot.strategies.volatility_breakout import (
        VolatilityExpansionBreakoutStrategy,
    )

    return StrategyRegistry(
        [
            StrategyEntry(
                strategy=MovingAverageTrendPullback(),
                validation_status=ValidationStatus.backtest_only,
                allowed_regimes=frozenset(),  # framework baseline: regime-agnostic
                priority=0,
                notes="Phase 4 baseline — framework validation only.",
            ),
            StrategyEntry(
                strategy=VolatilityExpansionBreakoutStrategy(),
                validation_status=ValidationStatus.backtest_only,
                allowed_regimes=frozenset({"volatility_expansion", "trend_up", "trend_down"}),
                priority=10,
                is_challenger=True,
                promotion_blocked_reason="awaiting Gate A out-of-sample validation",
                notes="Phase 12 candidate — disabled for demo/live until validated.",
            ),
            StrategyEntry(
                strategy=RegimeTrendContinuationStrategy(),
                validation_status=ValidationStatus.backtest_only,
                allowed_regimes=frozenset({"trend_up", "trend_down"}),
                priority=20,
                is_challenger=True,
                promotion_blocked_reason="awaiting Gate A out-of-sample validation",
                notes="Phase 13 candidate — disabled for demo/live until validated.",
            ),
            StrategyEntry(
                strategy=RangeMeanReversionVWAPStrategy(),
                validation_status=ValidationStatus.backtest_only,
                allowed_regimes=frozenset({"range"}),  # range / low-trend only
                priority=5,
                is_challenger=True,
                promotion_blocked_reason="disabled-by-default countertrend challenger; "
                "awaiting Gate A out-of-sample validation",
                notes="Phase 15 mean-reversion challenger — range-only, disabled for "
                "demo/live; no averaging down / martingale / grid.",
            ),
        ]
    )
