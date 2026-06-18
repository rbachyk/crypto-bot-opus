"""Funding-carry analyzer math: annualization, costs, drawdown, sign-flips, verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.analytics.funding_carry import (
    FundingCarryConfig,
    analyze_funding_carry,
)
from crypto_trading_bot.domain.market_data import Exchange, FundingRate

_INTERVAL_H = 8
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _series(rates: list[str], *, interval_hours: int = _INTERVAL_H) -> list[FundingRate]:
    """Build a settlement series at fixed ``interval_hours`` spacing from rate strings."""
    return [
        FundingRate(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            funding_time=_T0 + timedelta(hours=interval_hours * i),
            rate=Decimal(r),
            interval_hours=interval_hours,
        )
        for i, r in enumerate(rates)
    ]


def test_requires_at_least_two_settlements() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        analyze_funding_carry(_series(["0.0001"]))


def test_config_cost_components() -> None:
    cfg = FundingCarryConfig()  # 5.5 + 1 + 2 = 8.5 bps per fill
    assert cfg.per_fill_rate == Decimal("8.5") / Decimal("10000")
    # open+close both legs = 4 fills; flip = close+reopen perp = 2 fills.
    assert cfg.setup_cost == cfg.per_fill_rate * 4
    assert cfg.flip_cost == cfg.per_fill_rate * 2


def test_constant_positive_rate_over_a_year_is_positive_edge() -> None:
    # 1095 settlements of +0.0001 (1 bp / 8h) ≈ one full year. settlements/yr = 8760/8.
    n = 1095
    report = analyze_funding_carry(_series(["0.0001"] * n))

    assert report.n_settlements == n
    assert report.interval_hours == _INTERVAL_H
    assert report.settlements_per_year == Decimal(365 * 24) / Decimal(8)
    assert report.mean_rate == Decimal("0.0001")
    assert report.median_rate == Decimal("0.0001")
    assert report.pct_positive == Decimal("1")
    # Gross annualized = mean_rate * settlements_per_year (no cost drag).
    assert report.static_gross_annualized == Decimal("0.0001") * report.settlements_per_year
    # Static cumulative funding = Σ rate, before the one-time setup cost.
    assert report.static_cumulative == Decimal("0.0001") * n
    assert report.static_net_cumulative == report.static_cumulative - report.setup_cost
    # ~10.95%/yr gross; one-time setup amortized over a full year is tiny → net positive.
    assert report.static_net_annualized > 0
    assert report.edge_positive is True
    # No sign changes → ceiling collects the same magnitude, no flip drag.
    assert report.dynamic_flips == 0
    assert report.dynamic_cumulative == report.static_cumulative


def test_short_positive_window_loses_to_amortized_setup() -> None:
    # Same positive rate but only ~10 days: the one-time setup cost, annualized over a
    # short hold, swamps the funding collected → not a usable edge yet.
    report = analyze_funding_carry(_series(["0.0001"] * 30))
    assert report.static_gross_annualized > 0
    assert report.static_net_annualized < 0
    assert report.edge_positive is False


def test_constant_negative_rate_has_no_edge() -> None:
    report = analyze_funding_carry(_series(["-0.0001"] * 30))

    assert report.pct_positive == Decimal("0")
    assert report.static_gross_annualized < 0
    assert report.static_net_annualized < 0
    assert report.edge_positive is False
    # Short-perp funding curve only falls → its max drawdown is the full decline.
    assert report.static_max_drawdown == Decimal("0.0030")


def test_max_drawdown_tracks_adverse_funding_run() -> None:
    # Cumulative short-perp funding: +1, +2, -1, 0 → peak 2, trough -1 → drawdown 3.
    report = analyze_funding_carry(_series(["0.0010", "0.0010", "-0.0030", "0.0010"]))
    assert report.static_cumulative == Decimal("0.0000")
    assert report.static_max_drawdown == Decimal("0.0030")


def test_sign_flips_counted_and_charged_in_ceiling() -> None:
    # +, -, +, - → 3 sign changes; ceiling pays flip_cost per change.
    report = analyze_funding_carry(_series(["0.0002", "-0.0002", "0.0002", "-0.0002"]))
    assert report.dynamic_flips == 3
    # Always-collect magnitude = Σ|rate| = 0.0008; static cumulative nets to 0.
    assert report.dynamic_cumulative == Decimal("0.0008")
    assert report.static_cumulative == Decimal("0.0000")
    expected_net = report.dynamic_cumulative - report.setup_cost - Decimal(3) * report.flip_cost
    assert report.dynamic_net_cumulative == expected_net


def test_small_positive_rate_eaten_by_costs() -> None:
    # A barely-positive funding stream that does not clear the round-trip cost wall.
    report = analyze_funding_carry(_series(["0.000001"] * 4))
    assert report.mean_rate > 0
    assert report.static_net_annualized < 0
    assert report.edge_positive is False


def test_to_dict_is_json_safe_and_complete() -> None:
    report = analyze_funding_carry(_series(["0.0001", "0.0002", "-0.0001"]))
    d = report.to_dict()
    # Decimals serialized as strings; nested policy blocks present.
    assert isinstance(d["mean_rate"], str)
    assert set(d["static"]) == {
        "cumulative",
        "net_cumulative",
        "gross_annualized",
        "net_annualized",
        "max_drawdown",
    }
    assert set(d["always_collect_ceiling"]) == {
        "cumulative",
        "flips",
        "net_cumulative",
        "net_annualized",
    }
    assert d["edge_positive"] is report.edge_positive
