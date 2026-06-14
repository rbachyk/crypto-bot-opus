"""Conservative cost model: adverse fills only, separable cost components."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.backtest.costs import ZERO_COST_MODEL, ConservativeCostModel


def test_fills_are_always_adverse() -> None:
    cost = ConservativeCostModel(
        taker_fee_rate=Decimal("0"),
        half_spread_rate=Decimal("0.001"),
        slippage_rate=Decimal("0.001"),
    )
    ref = Decimal("100")
    # Buys fill higher, sells fill lower.
    assert cost.fill_price(ref, is_buy=True) == Decimal("100.2")
    assert cost.fill_price(ref, is_buy=False) == Decimal("99.8")


def test_zero_cost_model_is_neutral() -> None:
    ref = Decimal("100")
    assert ZERO_COST_MODEL.fill_price(ref, is_buy=True) == ref
    assert ZERO_COST_MODEL.fill_price(ref, is_buy=False) == ref
    assert ZERO_COST_MODEL.fee(Decimal("1000")) == Decimal("0")


def test_fee_and_cost_components() -> None:
    cost = ConservativeCostModel(
        taker_fee_rate=Decimal("0.001"),
        half_spread_rate=Decimal("0.0005"),
        slippage_rate=Decimal("0.002"),
    )
    assert cost.fee(Decimal("1000")) == Decimal("1.0")
    assert cost.spread_cost(Decimal("100"), Decimal("2")) == Decimal("0.1")
    assert cost.slippage_cost(Decimal("100"), Decimal("2")) == Decimal("0.4")


def test_negative_rates_rejected() -> None:
    import pytest

    with pytest.raises(ValueError):
        ConservativeCostModel(taker_fee_rate=Decimal("-0.1"))


# --- Phase 10: bps config, maker/taker fees, funding -------------------------


def test_from_bps_matches_defaults() -> None:
    # Default bps == the dataclass defaults (taker 5.5, maker 2, spread 2, slip 2).
    m = ConservativeCostModel.from_bps()
    assert m.taker_fee_rate == Decimal("0.00055")
    assert m.maker_fee_rate == Decimal("0.0002")
    assert m.half_spread_rate == Decimal("0.0001")  # spread 2 bps -> half 1 bp
    assert m.slippage_rate == Decimal("0.0002")


def test_from_bps_custom() -> None:
    m = ConservativeCostModel.from_bps(
        taker_fee_bps="10", maker_fee_bps="1", spread_bps="4", slippage_bps="3"
    )
    assert m.taker_fee_rate == Decimal("0.001")
    assert m.maker_fee_rate == Decimal("0.0001")
    assert m.half_spread_rate == Decimal("0.0002")
    assert m.slippage_rate == Decimal("0.0003")


def test_maker_vs_taker_fee() -> None:
    m = ConservativeCostModel(taker_fee_rate=Decimal("0.0005"), maker_fee_rate=Decimal("0.0001"))
    assert m.fee(Decimal("1000")) == Decimal("0.5")  # taker by default
    assert m.fee(Decimal("1000"), maker=True) == Decimal("0.1")


def test_funding_cost_is_prorated_and_conservative() -> None:
    m = ConservativeCostModel.from_bps(funding_bps_per_8h="10")  # 0.001 per 8h
    # Held exactly 8h on $1000 notional -> 0.001 * 1000 = 1.0.
    assert m.funding_cost(Decimal("1000"), 28800) == Decimal("1.0")
    # Held 4h -> half.
    assert m.funding_cost(Decimal("1000"), 14400) == Decimal("0.5")
    # No funding configured -> zero.
    assert ConservativeCostModel().funding_cost(Decimal("1000"), 28800) == Decimal("0")


def test_negative_funding_rejected() -> None:
    import pytest

    with pytest.raises(ValueError):
        ConservativeCostModel(funding_rate_8h=Decimal("-0.001"))
