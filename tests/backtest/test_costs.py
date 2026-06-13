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
