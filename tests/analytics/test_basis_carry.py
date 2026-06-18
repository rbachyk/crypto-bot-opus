"""Basis-carry analyzer: basis convergence P&L, alignment, stress, cost drags, verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.analytics.basis_carry import (
    BasisCarryConfig,
    BasisCarryPoint,
    analyze_basis_carry,
    build_basis_points,
)
from crypto_trading_bot.domain.market_data import Exchange, FundingRate, Kline, Timeframe

_INTERVAL_H = 8
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_NO_REBALANCE = BasisCarryConfig(rebalances_per_year=0)


def _t(i: int) -> datetime:
    return _T0 + timedelta(hours=_INTERVAL_H * i)


def _points(
    triples: list[tuple[str, str, str]], *, interval_hours: int = _INTERVAL_H
) -> list[BasisCarryPoint]:
    """(rate, perp_price, spot_price) per settlement at fixed spacing."""
    return [
        BasisCarryPoint(
            funding_time=_T0 + timedelta(hours=interval_hours * i),
            rate=Decimal(r),
            perp_price=Decimal(perp),
            spot_price=Decimal(spot),
            interval_hours=interval_hours,
        )
        for i, (r, perp, spot) in enumerate(triples)
    ]


def test_requires_two_points() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        analyze_basis_carry(_points([("0.0001", "100", "100")]), symbol="ETHUSDT")


def test_zero_basis_throughout_is_funding_only() -> None:
    # Perp == spot every settlement → no basis P&L; result is funding minus setup.
    n = 1095
    pts = _points([("0.0001", "100", "100")] * n)
    r = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    assert r.basis_return == Decimal("0")
    assert r.entry_basis_bps == Decimal("0")
    assert r.mean_basis_bps == Decimal("0")
    assert r.funding_return == Decimal("0.0001") * n
    assert r.total_net_return == r.funding_return - r.setup_cost
    assert r.edge_survives_basis is True


def test_basis_convergence_adds_profit() -> None:
    # Open with perp at a +1% premium (basis 1.0 on spot 100), converge to 0 at exit.
    # Short-perp/long-spot earns (basis_entry - basis_exit)/entry_perp = 1.0/101.
    pts = _points([("0", "101", "100"), ("0", "100.5", "100"), ("0", "100", "100")])
    r = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    assert r.entry_basis_bps == Decimal("100")  # 1.0 / 100 * 10000
    assert r.exit_basis_bps == Decimal("0")
    assert r.basis_return == Decimal("1") / Decimal("101")
    assert r.basis_return > 0


def test_basis_widening_is_a_loss() -> None:
    # Open at 0 basis, perp runs to a premium at exit → short-perp leg loses.
    pts = _points([("0", "100", "100"), ("0", "101", "100"), ("0", "102", "100")])
    r = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    assert r.basis_return < 0  # (0 - 2)/100
    assert r.basis_return == Decimal("-2") / Decimal("100")


def test_stress_uses_worst_exit_basis() -> None:
    # Basis peaks at +2 mid-window then settles at 0; stress forces exit at the peak.
    pts = _points([("0", "100", "100"), ("0", "102", "100"), ("0", "100", "100")])
    r = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    assert r.basis_return == Decimal("0")  # entry 0, exit 0
    assert r.basis_return_stress == Decimal("-2") / Decimal("100")  # forced exit at +2
    assert r.total_net_return_stress < r.total_net_return


def test_rebalance_drag_scales_with_time_and_reduces_edge() -> None:
    n = 1095  # ~1 year
    pts = _points([("0.0001", "100", "100")] * n)
    with_drag = analyze_basis_carry(pts, symbol="ETHUSDT")  # default weekly rebalance
    no_drag = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    assert with_drag.rebalance_drag_annualized > 0
    assert with_drag.rebalance_drag > 0
    assert with_drag.total_net_annualized < no_drag.total_net_annualized
    # drag ≈ rebalances * fraction * per_fill * fills
    cfg = BasisCarryConfig()
    expected = Decimal(52) * Decimal("0.05") * cfg.per_fill_rate * Decimal(2)
    assert with_drag.rebalance_drag_annualized == expected


def test_basis_statistics() -> None:
    pts = _points([("0", "101", "100"), ("0", "99", "100"), ("0", "100", "100")])
    r = analyze_basis_carry(pts, symbol="ETHUSDT", config=_NO_REBALANCE)
    # basis_bps: +100, -100, 0 → mean 0, min -100, max +100, 1/3 positive.
    assert r.mean_basis_bps == Decimal("0")
    assert r.min_basis_bps == Decimal("-100")
    assert r.max_basis_bps == Decimal("100")
    assert r.pct_basis_positive == Decimal(1) / Decimal(3)
    assert r.basis_vol_bps > 0


def test_to_dict_shape() -> None:
    pts = _points([("0.0001", "101", "100"), ("0.0001", "100", "100")])
    d = analyze_basis_carry(pts, symbol="ETHUSDT").to_dict()
    assert set(d["returns"]) == {
        "funding_return",
        "basis_return",
        "setup_cost",
        "rebalance_drag",
        "total_net_return",
    }
    assert set(d["annualized"]) == {
        "funding",
        "basis",
        "rebalance_drag",
        "total_net",
        "total_net_stress",
    }
    assert isinstance(d["basis_bps"]["mean"], str)
    assert d["edge_survives_basis"] is True or d["edge_survives_basis"] is False


# --------------------------------------------------------------------- alignment


def _kline(open_time: datetime, close: str, *, tf: Timeframe = Timeframe.h1) -> Kline:
    price = Decimal(close)
    return Kline(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        timeframe=tf,
        open_time=open_time,
        close_time=open_time + timedelta(milliseconds=tf.milliseconds),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("1"),
    )


def _funding(i: int, rate: str) -> FundingRate:
    return FundingRate(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        funding_time=_t(i),
        rate=Decimal(rate),
        interval_hours=_INTERVAL_H,
    )


def test_build_basis_points_aligns_on_timestamp() -> None:
    rates = [_funding(0, "0.0001"), _funding(1, "0.0002")]
    perp = [_kline(_t(0), "101"), _kline(_t(1), "102")]
    spot = [_kline(_t(0), "100"), _kline(_t(1), "100")]
    pts = build_basis_points(rates, perp, spot)
    assert len(pts) == 2
    assert pts[0].perp_price == Decimal("101")
    assert pts[0].spot_price == Decimal("100")
    assert pts[1].rate == Decimal("0.0002")


def test_build_basis_points_skips_unmatched_settlements() -> None:
    rates = [_funding(0, "0.0001"), _funding(1, "0.0002"), _funding(2, "0.0003")]
    perp = [_kline(_t(0), "101"), _kline(_t(2), "103")]  # missing t1
    spot = [_kline(_t(0), "100"), _kline(_t(1), "100")]  # missing t2
    pts = build_basis_points(rates, perp, spot)
    # Only t0 has both perp and spot.
    assert len(pts) == 1
    assert pts[0].funding_time == _t(0)
