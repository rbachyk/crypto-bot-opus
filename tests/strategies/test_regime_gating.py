"""Regime gating: detector approaches + standalone strategies tested only in allowed regimes."""

from __future__ import annotations

import pytest

from crypto_trading_bot.dashboard.experiment_jobs import build_experiment_strategy
from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy
from crypto_trading_bot.strategies.regime_gating import (
    FAMILY_GATE,
    REGIME_APPROACHES,
    build_detector,
    build_regime_gated_strategy,
    regime_approaches,
)


def test_detector_approaches_registry() -> None:
    # SMA-config variants plus the two non-MA indicator detectors.
    assert set(regime_approaches()) == {"base", "sensitive", "strict", "adx", "choppiness"}
    base = build_detector("base").config
    sensitive = build_detector("sensitive").config
    strict = build_detector("strict").config
    # The SMA approaches genuinely differ in how readily they call a trend.
    assert sensitive.trend_threshold < base.trend_threshold < strict.trend_threshold  # type: ignore[attr-defined]
    # The indicator approaches are different detector classes.
    assert type(build_detector("adx")).__name__ == "AdxRegimeDetector"
    assert type(build_detector("choppiness")).__name__ == "ChoppinessRegimeDetector"
    with pytest.raises(KeyError, match="unknown regime approach"):
        build_detector("nope")


def test_gated_strategy_is_routed_to_its_family_regimes() -> None:
    gated = build_regime_gated_strategy("regime_trend_continuation")
    assert isinstance(gated, RegimeRoutedStrategy)
    assert len(gated.members) == 1
    # A trend strategy is only allowed to act in trend regimes.
    assert gated.members[0].allowed_regimes == FAMILY_GATE["trend"][0]
    assert {"trend_up", "trend_down"} == gated.members[0].allowed_regimes


def test_gated_strategy_uses_the_requested_detector_approach() -> None:
    g = build_regime_gated_strategy("vol_expansion_breakout", detector="strict")
    assert g.detector.config.trend_threshold == REGIME_APPROACHES["strict"].trend_threshold


def test_experiment_builder_gates_single_strategies_by_default() -> None:
    # A standalone strategy is regime-gated (routed), not naked.
    gated = build_experiment_strategy("ma_trend_pullback", {})
    assert isinstance(gated, RegimeRoutedStrategy)
    # ...unless explicitly opted out for a gated-vs-naked comparison.
    naked = build_experiment_strategy("ma_trend_pullback", {"_detector": "none"})
    assert not isinstance(naked, RegimeRoutedStrategy)


def test_experiment_builder_strips_detector_key_from_config() -> None:
    # The _detector control must not leak into the strategy's own config (would be rejected).
    gated = build_experiment_strategy("regime_trend_continuation", {"_detector": "sensitive"})
    assert isinstance(gated, RegimeRoutedStrategy)
    assert gated.detector.config.trend_threshold == REGIME_APPROACHES["sensitive"].trend_threshold
