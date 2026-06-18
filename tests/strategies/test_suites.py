"""Strategy variants + suites: catalog, cartesian enumeration, build from config."""

from __future__ import annotations

import pytest

from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy
from crypto_trading_bot.strategies.suites import (
    FAMILY_ORDER,
    FAMILY_VARIANTS,
    all_variants,
    build_suite_from_config,
    enumerate_suites,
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
