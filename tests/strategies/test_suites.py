"""Strategy variants + suites: catalog, cartesian enumeration, build from config."""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy
from crypto_trading_bot.strategies.suites import (
    FAMILY_ORDER,
    FAMILY_VARIANTS,
    VariantScreenResult,
    all_variants,
    build_suite_from_config,
    enumerate_suites,
    select_viable_variants,
    variant,
)


def test_each_family_has_at_least_one_variant() -> None:
    for family in FAMILY_ORDER:
        assert len(FAMILY_VARIANTS[family]) >= 1
        assert all(v.family == family for v in FAMILY_VARIANTS[family])


def test_variant_names_are_unique() -> None:
    names = [v.name for v in all_variants()]
    assert len(names) == len(set(names))


def test_enumerate_suites_is_the_cartesian_product() -> None:
    expected = 1
    for family in FAMILY_ORDER:
        expected *= len(FAMILY_VARIANTS[family])
    suites = enumerate_suites()
    assert len(suites) == expected
    # Each suite names one variant per family.
    for s in suites:
        assert set(s.variant_by_family) == set(FAMILY_ORDER)


def test_build_suite_from_config_builds_a_routed_strategy() -> None:
    s = enumerate_suites()[0]
    strat = build_suite_from_config(s.variant_by_family)
    assert isinstance(strat, RegimeRoutedStrategy)
    assert len(strat.members) == len(FAMILY_ORDER)
    assert strat.config_hash()


def test_build_suite_rejects_unknown_variant() -> None:
    with pytest.raises(KeyError, match="unknown variant"):
        build_suite_from_config({"trend": "does_not_exist"})


def test_build_suite_rejects_family_mismatch() -> None:
    # A range variant placed under the trend family is rejected.
    range_variant = FAMILY_VARIANTS["range"][0].name
    with pytest.raises(ValueError, match="not 'trend'"):
        build_suite_from_config({"trend": range_variant})


def test_variant_lookup() -> None:
    assert variant("trend_base").family == "trend"
    with pytest.raises(KeyError):
        variant("nope")


def test_max_per_family_caps_the_product() -> None:
    # The product is bounded by the cap, regardless of how many variants the catalog holds.
    suites = enumerate_suites(max_per_family=1)
    assert len(suites) == 1
    suites2 = enumerate_suites(max_per_family=2)
    assert len(suites2) <= 2 ** len(FAMILY_ORDER)


def test_only_restricts_to_a_viable_subset() -> None:
    only = {"trend": ["trend_base"], "range": ["range_base"], "breakout": ["breakout_base"]}
    suites = enumerate_suites(only=only)
    assert len(suites) == 1
    assert suites[0].variant_by_family == {
        "trend": "trend_base",
        "range": "range_base",
        "breakout": "breakout_base",
    }


def test_select_viable_keeps_top_per_family_by_oos_net() -> None:
    results = [
        VariantScreenResult("trend_base", "trend", Decimal("10"), True, 40),
        VariantScreenResult("trend_high_rr", "trend", Decimal("30"), True, 40),
        VariantScreenResult("trend_selective", "trend", Decimal("20"), False, 40),
        VariantScreenResult("range_base", "range", Decimal("5"), True, 40),
    ]
    viable = select_viable_variants(results, per_family=2)
    # Top 2 trend variants by OOS net, in descending order; the single range variant kept.
    assert viable["trend"] == ["trend_high_rr", "trend_selective"]
    assert viable["range"] == ["range_base"]


def test_select_viable_drops_variants_below_min_trades() -> None:
    results = [
        VariantScreenResult("trend_base", "trend", Decimal("10"), True, 0),
        VariantScreenResult("trend_high_rr", "trend", Decimal("30"), True, 5),
    ]
    viable = select_viable_variants(results, per_family=2, min_trades=1)
    assert viable["trend"] == ["trend_high_rr"]


def test_screen_then_combine_bounds_growth() -> None:
    # A catalog with many variants per family still produces a small product once screened.
    results = [
        VariantScreenResult(v.name, v.family, Decimal(str(i)), True, 40)
        for i, v in enumerate(all_variants())
    ]
    viable = select_viable_variants(results, per_family=2)
    suites = enumerate_suites(only=viable, max_per_family=2)
    assert len(suites) <= 2 ** len(FAMILY_ORDER)
