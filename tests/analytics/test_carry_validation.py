"""Carry validation gates: walk-forward time-robustness + cost sensitivity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.analytics.carry_validation import (
    cost_sensitivity_funding,
    validate_funding_carry,
    walk_forward_funding,
)
from crypto_trading_bot.domain.market_data import Exchange, FundingRate

_INTERVAL_H = 8
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _series(rates: list[str]) -> list[FundingRate]:
    return [
        FundingRate(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            funding_time=_T0 + timedelta(hours=_INTERVAL_H * i),
            rate=Decimal(r),
            interval_hours=_INTERVAL_H,
        )
        for i, r in enumerate(rates)
    ]


def test_walk_forward_robust_when_every_fold_is_positive() -> None:
    # A consistently fat positive funding stream — every fold should clear costs.
    rates = _series(["0.0005"] * 240)  # 0.05%/settlement, ~54%/yr gross, way over costs
    wf = walk_forward_funding(rates, n_folds=8)
    assert wf.n_folds == 8
    assert wf.folds_positive == 8 and wf.robust is True
    assert wf.mean_net_annualized > 0
    assert all(f.edge_positive for f in wf.folds)


def test_walk_forward_fragile_when_edge_is_one_slice() -> None:
    # Positive only because of one fat slice; the rest is ~flat/negative funding.
    rates = _series(["0.0006"] * 60 + ["-0.00005"] * 180)
    wf = walk_forward_funding(rates, n_folds=8)
    # The full window can look positive-ish, but most folds are not net-positive.
    assert wf.folds_positive < 6
    assert wf.robust is False


def test_cost_sensitivity_breakeven_and_robustness() -> None:
    rates = _series(["0.0005"] * 200)
    cs = cost_sensitivity_funding(rates)
    assert cs.breakeven_multiple is not None and cs.breakeven_multiple > Decimal("1.5")
    assert cs.robust is True
    # Net annualized must fall as costs rise (monotone non-increasing).
    nets = [p.net_annualized for p in cs.points]
    assert nets == sorted(nets, reverse=True)


def test_cost_sensitivity_fragile_for_a_thin_edge() -> None:
    # Thin edge over a SHORT window — the one-time setup cost still amortizes large, so a
    # modest cost bump breaks it (positive at 1x, but break-even below the 1.5x bar).
    rates = _series(["0.000088"] * 50)
    cs = cost_sensitivity_funding(rates)
    assert cs.points[0].edge_positive is True  # positive at base costs
    assert cs.breakeven_multiple is not None and cs.breakeven_multiple < Decimal("1.5")
    assert cs.robust is False


def test_combined_verdict_shapes() -> None:
    v = validate_funding_carry(_series(["0.0005"] * 200), n_folds=8)
    assert v["passed"] is True
    assert "walk_forward" in v and "cost_sensitivity" in v and v["reasons"]


def test_walk_forward_rejects_too_few_settlements() -> None:
    with pytest.raises(ValueError, match="need >="):
        walk_forward_funding(_series(["0.0005"] * 10), n_folds=8)
