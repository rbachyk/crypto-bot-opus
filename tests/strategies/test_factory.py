"""Strategy factory: build by name + config overrides (coerced), family mapping, errors."""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_trading_bot.strategies.factory import (
    STRATEGY_FAMILIES,
    build_strategy,
    family_of,
    strategy_names,
)


def test_all_registered_strategies_build_with_defaults() -> None:
    for name in strategy_names():
        strat = build_strategy(name)
        assert strat.name == name
        assert strat.config_hash()  # stable config version


def test_families_cover_trend_range_breakout() -> None:
    assert {"trend", "range", "breakout"} <= set(STRATEGY_FAMILIES.values())
    assert family_of("vol_expansion_breakout") == "breakout"
    assert family_of("range_mean_reversion_vwap") == "range"
    assert family_of("regime_router_default") == "combination"


def test_regime_router_combination_builds() -> None:
    strat = build_strategy("regime_router_default")
    assert strat.name == "regime_router_default"
    assert strat.config_hash()


def test_regime_router_takes_no_overrides() -> None:
    with pytest.raises(KeyError, match="no config overrides"):
        build_strategy("regime_router_default", {"x": "1"})


def test_config_override_on_baseline_kwargs() -> None:
    strat = build_strategy("ma_trend_pullback", {"fast_period": "5", "reward_rr": "3"})
    assert strat.fast_period == 5  # coerced to int
    assert strat.reward_rr == Decimal("3")  # coerced to Decimal


def test_config_override_on_config_dataclass() -> None:
    a = build_strategy("regime_trend_continuation")
    b = build_strategy("regime_trend_continuation", {"target_rr": "2.5"})
    assert b.config.target_rr == Decimal("2.5")
    assert a.config_hash() != b.config_hash()  # different config → different version


def test_unknown_strategy_rejected() -> None:
    with pytest.raises(KeyError, match="unknown strategy"):
        build_strategy("does_not_exist")


def test_unknown_override_key_rejected() -> None:
    with pytest.raises(KeyError, match="unknown override"):
        build_strategy("regime_trend_continuation", {"not_a_param": "1"})
    with pytest.raises(KeyError, match="unknown override"):
        build_strategy("ma_trend_pullback", {"not_a_param": "1"})
