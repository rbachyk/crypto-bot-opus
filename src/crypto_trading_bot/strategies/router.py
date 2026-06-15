"""Inspectable, deterministic strategy router (Phase 14).

Given the current market regime, symbol, and trading mode, the router selects **at most
one** eligible strategy from a :class:`StrategyRegistry` and returns a structured,
explainable :class:`RouterDecision` — including every rejected strategy with a reason
code, or an explicit no-trade reason when nothing is eligible.

The router **selects only**. It never evaluates signals, sizes risk, places orders, or
contacts an exchange. The flow remains:

    market data → regime detector → registry → router (selection) → strategy proposal
    → risk engine (final authority) → execution

so the router cannot bypass the risk engine and cannot enable a strategy for demo/live
that its validation status / config does not already permit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from crypto_trading_bot.domain.enums import MarketRegime, TradingMode
from crypto_trading_bot.strategies.registry import StrategyEntry, StrategyRegistry


def _is_tradeable_regime(regime: str) -> bool:
    try:
        return MarketRegime(regime).is_tradeable
    except ValueError:
        return False


@dataclass(frozen=True)
class StrategyRejection:
    name: str
    version: str
    config_version: str
    validation_status: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "config_version": self.config_version,
            "validation_status": self.validation_status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RouterDecision:
    timestamp: datetime
    bot_instance_id: str
    symbol: str
    trading_mode: str
    regime: str | None
    regime_tradeable: bool
    candidate_strategies: tuple[str, ...]
    eligible_strategies: tuple[str, ...]
    rejected: tuple[StrategyRejection, ...]
    chosen_strategy: str | None
    chosen_version: str | None
    chosen_config_version: str | None
    chosen_validation_status: str | None
    no_trade_reason: str | None

    @property
    def has_selection(self) -> bool:
        return self.chosen_strategy is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "bot_instance_id": self.bot_instance_id,
            "symbol": self.symbol,
            "trading_mode": self.trading_mode,
            "regime": self.regime,
            "regime_tradeable": self.regime_tradeable,
            "candidate_strategies": list(self.candidate_strategies),
            "eligible_strategies": list(self.eligible_strategies),
            "rejected": [r.to_dict() for r in self.rejected],
            "chosen_strategy": self.chosen_strategy,
            "chosen_version": self.chosen_version,
            "chosen_config_version": self.chosen_config_version,
            "chosen_validation_status": self.chosen_validation_status,
            "no_trade_reason": self.no_trade_reason,
        }


class StrategyRouter:
    def __init__(self, registry: StrategyRegistry, *, bot_instance_id: str = "opus") -> None:
        self.registry = registry
        self.bot_instance_id = bot_instance_id

    def select(
        self,
        *,
        regime: str | None,
        symbol: str,
        trading_mode: TradingMode,
        timestamp: datetime | None = None,
    ) -> RouterDecision:
        ts = timestamp or datetime.now(UTC)
        entries = self.registry.all()
        candidates = tuple(e.name for e in entries)
        regime_tradeable = bool(regime) and _is_tradeable_regime(regime or "")

        eligible: list[StrategyEntry] = []
        rejected: list[StrategyRejection] = []
        for entry in entries:
            reason = self._reject_reason(
                entry,
                regime=regime,
                regime_tradeable=regime_tradeable,
                trading_mode=trading_mode,
                symbol=symbol,
            )
            if reason is None:
                eligible.append(entry)
            else:
                rejected.append(
                    StrategyRejection(
                        name=entry.name,
                        version=entry.version,
                        config_version=entry.config_version,
                        validation_status=entry.validation_status.value,
                        reason=reason,
                    )
                )

        # Deterministic tie-break: highest priority, then name ascending.
        chosen = (
            sorted(eligible, key=lambda e: (-e.priority, e.name))[0] if eligible else None
        )
        no_trade_reason = (
            None
            if chosen is not None
            else self._no_trade_reason(entries, regime=regime, regime_tradeable=regime_tradeable)
        )
        return RouterDecision(
            timestamp=ts,
            bot_instance_id=self.bot_instance_id,
            symbol=symbol,
            trading_mode=trading_mode.value,
            regime=regime,
            regime_tradeable=regime_tradeable,
            candidate_strategies=candidates,
            eligible_strategies=tuple(e.name for e in eligible),
            rejected=tuple(rejected),
            chosen_strategy=chosen.name if chosen else None,
            chosen_version=chosen.version if chosen else None,
            chosen_config_version=chosen.config_version if chosen else None,
            chosen_validation_status=chosen.validation_status.value if chosen else None,
            no_trade_reason=no_trade_reason,
        )

    # ----------------------------------------------------------- internals
    def _reject_reason(
        self,
        entry: StrategyEntry,
        *,
        regime: str | None,
        regime_tradeable: bool,
        trading_mode: TradingMode,
        symbol: str,
    ) -> str | None:
        """First applicable rejection reason, or ``None`` if eligible (ordered)."""
        if not entry.enabled:
            return "disabled"
        if not entry.supports_symbol(symbol):
            return "symbol_not_supported"
        if not regime:
            return "insufficient_regime_data"
        if not regime_tradeable:
            return "regime_no_trade"
        if not entry.allows_regime(regime):
            return "regime_not_allowed"
        if trading_mode not in entry.effective_modes():
            # Validation status does not permit this mode (e.g. backtest-only in demo).
            return "mode_not_approved"
        if entry.requires_live_flag(trading_mode) and not entry.strategy.enabled_for_live:
            # Belt-and-suspenders: demo/live additionally require the strategy's own flag.
            return "not_enabled_for_live"
        return None

    def _no_trade_reason(
        self,
        entries: Sequence[StrategyEntry],
        *,
        regime: str | None,
        regime_tradeable: bool,
    ) -> str:
        if not entries:
            return "no_strategies_registered"
        if not regime:
            return "insufficient_regime_data"
        if not regime_tradeable:
            return "no_trade_regime"
        return "no_eligible_strategy"
