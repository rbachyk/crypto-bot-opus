"""Regime-gate a single strategy + a registry of regime-detector approaches.

A standalone strategy backtested naked trades in *every* regime — so a trend strategy is graded
on range chop it was never meant to touch, and fails by design. The honest way to test any
strategy is the way it would actually run: **only in its allowed regimes**, picked by a regime
detector each bar. :func:`build_regime_gated_strategy` wraps one strategy in a single-member
:class:`~crypto_trading_bot.strategies.combination.RegimeRoutedStrategy` gated to its family's
regimes — the same routing the live combination uses.

We also keep several **detector approaches** (:data:`REGIME_APPROACHES`) so a strategy can be
re-screened under different regime definitions — the detector is a research variable, not a
constant. All approaches are memoryless (safe to re-run on backtest slices).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from crypto_trading_bot.features.regime import (
    RegimeConfig,
    RegimeDetector,
    RegimeDetectorProtocol,
)
from crypto_trading_bot.features.regime_indicators import (
    AdxRegimeDetector,
    ChoppinessRegimeDetector,
)
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy, StrategyMember
from crypto_trading_bot.strategies.factory import build_strategy, family_of

# family -> (allowed regimes, routing priority). The single source of truth for regime gating;
# suites.py imports this so the gate is identical for standalone tests and cross-family suites.
FAMILY_GATE: dict[str, tuple[frozenset[str], int]] = {
    "trend": (frozenset({"trend_up", "trend_down"}), 20),
    "breakout": (frozenset({"volatility_expansion", "trend_up", "trend_down"}), 10),
    "range": (frozenset({"range"}), 5),
}

# SMA/EMA-based config variants of the base detector. `sensitive` calls trends earlier,
# `strict` only on strong moves.
REGIME_APPROACHES: dict[str, RegimeConfig] = {
    "base": RegimeConfig(),
    "sensitive": RegimeConfig(
        trend_threshold=0.002, range_trend_max=0.002, high_vol_threshold=0.016
    ),
    "strict": RegimeConfig(
        trend_threshold=0.006, range_trend_max=0.006, high_vol_threshold=0.010
    ),
}

# All selectable detector approaches (memoryless — re-run-safe on backtest slices). `adx` and
# `choppiness` use genuinely different indicators (directional movement / Choppiness Index +
# Donchian), not a moving-average crossover, so they give an independent second opinion.
ALL_APPROACHES = [*REGIME_APPROACHES, "adx", "choppiness"]

DEFAULT_APPROACH = "base"


def regime_approaches() -> list[str]:
    return list(ALL_APPROACHES)


def build_detector(name: str = DEFAULT_APPROACH) -> RegimeDetectorProtocol:
    if name in REGIME_APPROACHES:
        return RegimeDetector(REGIME_APPROACHES[name])
    if name == "adx":
        return AdxRegimeDetector()
    if name == "choppiness":
        return ChoppinessRegimeDetector()
    raise KeyError(f"unknown regime approach: {name!r} (have {sorted(ALL_APPROACHES)})")


def build_regime_gated_strategy(
    strategy_name: str,
    config: Mapping[str, Any] | None = None,
    *,
    detector: str = DEFAULT_APPROACH,
) -> Strategy:
    """Wrap a single strategy so it only trades in its family's allowed regimes (detector-gated).

    A family with no defined gate (e.g. a composite) is returned ungated. The result is a
    drop-in :class:`Strategy`, so it backtests through the same path as everything else.
    """
    family = family_of(strategy_name)
    if family not in FAMILY_GATE:
        return build_strategy(strategy_name, config)
    regimes, priority = FAMILY_GATE[family]
    member = StrategyMember(build_strategy(strategy_name, config), regimes, priority)
    return RegimeRoutedStrategy(
        [member], detector=build_detector(detector), name=f"gated_{strategy_name}"
    )
