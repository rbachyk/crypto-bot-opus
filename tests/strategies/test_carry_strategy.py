"""Funding-carry strategy contract: open/hold/unwind/no-trade decisions + reason codes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Exchange, FundingRate
from crypto_trading_bot.strategies.carry import (
    CarryAction,
    CarryLeg,
    CarryState,
    CarryStrategyConfig,
    FundingCarryStrategy,
)

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _funding(n: int, rate: str) -> list[FundingRate]:
    return [
        FundingRate(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            funding_time=_T0 + timedelta(hours=8 * i),
            rate=D(rate),
            interval_hours=8,
        )
        for i in range(n)
    ]


def test_disabled_for_live_by_default() -> None:
    assert FundingCarryStrategy().enabled_for_live is False


def test_config_hash_is_stable_and_param_sensitive() -> None:
    a = FundingCarryStrategy()
    b = FundingCarryStrategy(CarryStrategyConfig(open_hurdle_annualized=D("0.10")))
    assert a.config_hash() == FundingCarryStrategy().config_hash()
    assert a.config_hash() != b.config_hash()


def test_insufficient_history_is_no_trade() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(5, "0.0001")))
    assert p.action == CarryAction.no_trade
    assert p.reason_codes == ("insufficient_funding_history",)


def test_strong_positive_funding_opens_short_perp_long_spot() -> None:
    # +0.0001/8h ≈ 10.95%/yr, all positive → clears the 5%/yr open hurdle.
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(60, "0.0001"), basis_bps=D("5")))
    assert p.action == CarryAction.open_carry
    assert p.leg == CarryLeg.short_perp_long_spot
    assert p.reason_codes == ("funding_edge_clears_open_hurdle",)
    assert p.features["funding_gross_annualized"] is not None


def test_weak_funding_below_hurdle_no_trade() -> None:
    # ~2.2%/yr trailing net — below the 5%/yr open hurdle.
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(60, "0.00002")))
    assert p.action == CarryAction.no_trade
    assert "funding_edge_below_open_hurdle" in p.reason_codes


def test_wide_basis_blocks_entry() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(60, "0.0001"), basis_bps=D("120")))
    assert p.action == CarryAction.no_trade
    assert "basis_too_wide" in p.reason_codes


def test_negative_funding_carry_disabled_by_default() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(60, "-0.0001")))
    assert p.action == CarryAction.no_trade
    assert p.reason_codes == ("negative_funding_carry_disabled",)


def test_negative_funding_carry_allowed_when_configured() -> None:
    strat = FundingCarryStrategy(CarryStrategyConfig(allow_negative_funding_carry=True))
    p = strat.propose(CarryState(recent_funding=_funding(60, "-0.0001")))
    assert p.action == CarryAction.open_carry
    assert p.leg == CarryLeg.long_perp_short_spot


def test_open_position_holds_while_edge_intact() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(
        CarryState(recent_funding=_funding(60, "0.0001"), basis_bps=D("5"), position_open=True)
    )
    assert p.action == CarryAction.hold
    assert p.reason_codes == ("hold_carry",)


def test_open_position_unwinds_when_edge_decays() -> None:
    # ~1.1%/yr trailing net — below the 2%/yr close hurdle → unwind.
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(60, "0.00001"), position_open=True))
    assert p.action == CarryAction.unwind
    assert p.reason_codes == ("edge_decayed_below_close_hurdle",)


def test_open_position_unwinds_when_basis_blows_out() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(
        CarryState(recent_funding=_funding(60, "0.0001"), basis_bps=D("200"), position_open=True)
    )
    assert p.action == CarryAction.unwind
    assert p.reason_codes == ("basis_too_wide",)


def test_holding_with_unusable_data_unwinds_for_safety() -> None:
    strat = FundingCarryStrategy()
    p = strat.propose(CarryState(recent_funding=_funding(3, "0.0001"), position_open=True))
    assert p.action == CarryAction.unwind
    assert p.reason_codes == ("insufficient_funding_history",)


def test_proposal_to_dict_shape() -> None:
    strat = FundingCarryStrategy()
    d = strat.propose(CarryState(recent_funding=_funding(60, "0.0001"))).to_dict()
    assert set(d) == {"action", "leg", "rationale", "reason_codes", "features"}
    assert d["action"] == "open_carry"
