"""Financing model: return on deployed capital, risk-free excess, survival verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.analytics.basis_carry import (
    BasisCarryConfig,
    BasisCarryPoint,
    analyze_basis_carry,
)
from crypto_trading_bot.analytics.carry_financing import (
    FinancingConfig,
    apply_financing,
)

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_NO_REBALANCE = BasisCarryConfig(rebalances_per_year=0)


def _flat_basis(net_notional: str, *, n: int = 1095) -> object:
    """A basis report whose total_net_annualized ≈ ``net_notional`` (zero basis, set funding).

    Per-settlement rate r over n≈1 year gives funding_return = n*r and net ≈ that minus the
    tiny one-time setup; we pick r so total_net_annualized rounds to the target for asserting.
    """
    rate = (D(net_notional)) / D(1095)  # funding_annualized = rate * 1095 = net_notional
    pts = [
        BasisCarryPoint(
            funding_time=_T0 + timedelta(hours=8 * i),
            rate=rate,
            perp_price=D("100"),
            spot_price=D("100"),
        )
        for i in range(n)
    ]
    return analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)


def test_capital_multiple_and_return_on_capital() -> None:
    basis = _flat_basis("0.075")  # ~7.5%/yr on notional
    # Default: spot 1.0 + margin 0.5 = 1.5x capital; risk-free 4%.
    all_in = apply_financing(basis)
    assert all_in.capital_multiple == D("1.5")
    # return on capital = notional net / 1.5
    expected = basis.total_net_annualized / D("1.5")
    assert all_in.return_on_capital == expected
    assert all_in.excess_over_risk_free == expected - D("0.04")


def test_thin_excess_still_survives() -> None:
    # ~7.1%/yr notional / 1.5 ≈ 4.7% on capital → just above 4% risk-free.
    basis = _flat_basis("0.071")
    all_in = apply_financing(basis)
    assert all_in.return_on_capital > D("0.04")
    assert all_in.excess_over_risk_free > 0
    assert all_in.edge_survives_financing is True


def test_high_margin_buffer_kills_the_edge() -> None:
    basis = _flat_basis("0.071")
    # 2x capital buffer: 7.1% / 2 = 3.55% on capital < 4% risk-free.
    all_in = apply_financing(basis, config=FinancingConfig(perp_margin_fraction=D("1.0")))
    assert all_in.capital_multiple == D("2")
    assert all_in.return_on_capital < D("0.04")
    assert all_in.excess_over_risk_free < 0
    assert all_in.edge_survives_financing is False


def test_higher_risk_free_raises_the_bar() -> None:
    basis = _flat_basis("0.071")
    survives = apply_financing(basis, config=FinancingConfig(risk_free_apr=D("0.02")))
    fails = apply_financing(basis, config=FinancingConfig(risk_free_apr=D("0.06")))
    assert survives.edge_survives_financing is True
    assert fails.edge_survives_financing is False


def test_asset_borrow_drags_reverse_carry() -> None:
    basis = _flat_basis("0.075")
    no_borrow = apply_financing(basis)
    with_borrow = apply_financing(basis, config=FinancingConfig(asset_borrow_apr=D("0.03")))
    assert with_borrow.return_on_capital < no_borrow.return_on_capital


def test_stress_uses_basis_stress_net() -> None:
    # Build a report whose stress net differs from base (adverse exit basis).
    pts = [
        BasisCarryPoint(
            funding_time=_T0 + timedelta(hours=8 * i),
            rate=D("0.0001"),
            perp_price=D("100") if i != 1 else D("102"),  # mid-window basis spike
            spot_price=D("100"),
        )
        for i in range(3)
    ]
    basis = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    all_in = apply_financing(basis)
    assert all_in.return_on_capital_stress < all_in.return_on_capital
    assert all_in.net_annualized_notional_stress == basis.total_net_annualized_stress


def test_zero_capital_multiple_rejected() -> None:
    basis = _flat_basis("0.075")
    bad = FinancingConfig(spot_capital_fraction=D("0"), perp_margin_fraction=D("0"))
    with pytest.raises(ValueError, match="capital_multiple must be positive"):
        apply_financing(basis, config=bad)


def test_to_dict_shape() -> None:
    d = apply_financing(_flat_basis("0.075")).to_dict()
    assert isinstance(d["return_on_capital"], str)
    assert set(d) >= {
        "capital_multiple",
        "return_on_capital",
        "return_on_capital_stress",
        "excess_over_risk_free",
        "excess_over_risk_free_stress",
        "edge_survives_financing",
        "edge_survives_financing_stress",
    }
