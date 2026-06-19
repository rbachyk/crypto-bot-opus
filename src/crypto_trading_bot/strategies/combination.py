"""Regime-routed strategy combination — run several families together, gated by regime.

The roadmap step "test strategy combinations across families": instead of one strategy, a
**combination** holds one member per family (trend / range / breakout) and, each bar, the
**regime detector picks which member applies** to the current market state. This is the
*detected-regime → strategy → executor* path as a single :class:`Strategy`, so it drops into the
multi-symbol combined backtest unchanged and can be compared like any other strategy.

Routing rule: classify the regime; if it is a **no-trade** regime, stay flat; otherwise pick the
highest-priority member whose `allowed_regimes` include it (empty = any tradeable regime) and
delegate to its `evaluate`. The member's own no-trade logic still applies on top.

Note on the detector: the *memoryless* base `RegimeDetector` is used by default because the
backtest runner only calls `evaluate` on **flat** bars (skipping bars while a position is open),
which would leave a stateful hysteresis detector with stale state. Live/monitoring paths that see
every bar can pass a `StableRegimeDetector` instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeDetector, RegimeDetectorProtocol
from crypto_trading_bot.strategies.base import Signal, Strategy, no_trade


@dataclass(frozen=True)
class StrategyMember:
    """One family member in a combination, with the regimes it is allowed to act in."""

    strategy: Strategy
    allowed_regimes: frozenset[str]  # empty => any tradeable regime
    priority: int = 0


class RegimeRoutedStrategy(Strategy):
    """A combination of family strategies routed by the detected market regime."""

    version = "0.1.0"
    enabled_for_live = False

    def __init__(
        self,
        members: Sequence[StrategyMember],
        *,
        detector: RegimeDetectorProtocol | None = None,
        name: str = "regime_router",
    ) -> None:
        if not members:
            raise ValueError("a combination needs at least one member")
        self.members = sorted(members, key=lambda m: -m.priority)
        self.detector = detector or RegimeDetector()
        self.name = name

    @property
    def warmup(self) -> int:
        return max([m.strategy.warmup for m in self.members] + [self.detector.config.min_bars])

    def params(self) -> dict[str, str]:
        # Config version reflects each member's config + its regime gating.
        return {
            m.strategy.name: f"{m.strategy.config_hash()}@{sorted(m.allowed_regimes)}:{m.priority}"
            for m in self.members
        }

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if len(history) < self.warmup:
            return no_trade(["insufficient_history"])
        window = self.detector.config.min_bars
        snap = self.detector.classify(history[-window:])
        regime = str(snap.regime)
        if not snap.regime.is_tradeable:
            return no_trade([f"no_trade_regime:{regime}"], regime=regime)
        for member in self.members:
            if not member.allowed_regimes or regime in member.allowed_regimes:
                signal = member.strategy.evaluate(history)
                return signal if signal.regime is not None else replace(signal, regime=regime)
        return no_trade([f"no_strategy_for_regime:{regime}"], regime=regime)


def build_default_combination(name: str = "regime_router_default") -> RegimeRoutedStrategy:
    """The default trend/range/breakout combination, each member gated to its contract regimes.

    Members + regime gates mirror the default registry (`strategies/registry.py`): trend
    continuation in `trend_*`, mean reversion in `range`, volatility breakout in
    `volatility_expansion` + trends. The framework baseline is intentionally excluded so this is a
    clean cross-family combination.
    """
    from crypto_trading_bot.strategies.mean_reversion import RangeMeanReversionVWAPStrategy
    from crypto_trading_bot.strategies.trend_continuation import RegimeTrendContinuationStrategy
    from crypto_trading_bot.strategies.volatility_breakout import (
        VolatilityExpansionBreakoutStrategy,
    )

    members = [
        StrategyMember(
            RegimeTrendContinuationStrategy(), frozenset({"trend_up", "trend_down"}), priority=20
        ),
        StrategyMember(
            VolatilityExpansionBreakoutStrategy(),
            frozenset({"volatility_expansion", "trend_up", "trend_down"}),
            priority=10,
        ),
        StrategyMember(RangeMeanReversionVWAPStrategy(), frozenset({"range"}), priority=5),
    ]
    return RegimeRoutedStrategy(members, name=name)
