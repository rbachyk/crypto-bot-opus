"""Paper carry execution: risk-approved sizing, broker mechanics, runner cycle, isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.enums import PositionSide, RejectReason
from crypto_trading_bot.domain.market_data import Exchange, FundingRate, Kline, Timeframe
from crypto_trading_bot.execution.carry import (
    CarryEvent,
    CarryRunConfig,
    CarryRunner,
    PaperCarryBroker,
    build_carry_events,
)
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, CarryRiskProposal, MarketConditions
from crypto_trading_bot.strategies.carry import CarryLeg, CarryStrategyConfig, FundingCarryStrategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _event(i: int, rate: str, perp: str = "100", spot: str = "100") -> CarryEvent:
    return CarryEvent(
        funding_time=_T0 + timedelta(hours=8 * i),
        rate=D(rate),
        perp_price=D(perp),
        spot_price=D(spot),
    )


# --------------------------------------------------------------- risk sizing


def test_evaluate_carry_sizes_and_approves() -> None:
    engine = RiskEngine(RiskConfig(carry_capital_pct=D("25"), carry_capital_multiple=D("1.5")))
    acct = AccountState.fresh(D("100"))
    proposal = CarryRiskProposal(
        symbol="ETHUSDT", leg_side=PositionSide.short, reference_price=D("100")
    )
    d = engine.evaluate_carry(proposal, acct)
    assert d.approved
    # 25% of 100 equity = 25 notional at price 100 => 0.25 units.
    assert d.approved_quantity == D("0.25")
    assert d.notional == D("25")


def test_evaluate_carry_rejects_when_capital_exceeds_balance() -> None:
    engine = RiskEngine(RiskConfig(carry_capital_pct=D("50"), carry_capital_multiple=D("1.5")))
    # 50% notional * 1.5 multiple = 75% of equity tied up; balance only 50.
    acct = AccountState(equity=D("100"), available_balance=D("50"))
    proposal = CarryRiskProposal(
        symbol="ETHUSDT", leg_side=PositionSide.short, reference_price=D("100")
    )
    d = engine.evaluate_carry(proposal, acct)
    assert not d.approved
    assert d.reason == RejectReason.insufficient_balance


def test_evaluate_carry_honors_shared_gates() -> None:
    engine = RiskEngine()
    acct = AccountState.fresh(D("100"))
    proposal = CarryRiskProposal(
        symbol="ETHUSDT", leg_side=PositionSide.short, reference_price=D("100")
    )
    stopped = engine.evaluate_carry(
        proposal, acct, market=MarketConditions(emergency_stop_active=True)
    )
    assert not stopped.approved
    assert stopped.reason == RejectReason.emergency_stop_active

    disabled = RiskEngine(RiskConfig(disabled_strategies=frozenset({"funding_carry"})))
    d2 = disabled.evaluate_carry(
        CarryRiskProposal(
            symbol="ETHUSDT",
            leg_side=PositionSide.short,
            reference_price=D("100"),
            strategy_name="funding_carry",
        ),
        acct,
    )
    assert d2.reason == RejectReason.strategy_disabled


def test_evaluate_carry_rejects_requested_capital_over_ceiling() -> None:
    engine = RiskEngine(RiskConfig(max_carry_capital_pct=D("50")))
    acct = AccountState.fresh(D("100"))
    proposal = CarryRiskProposal(
        symbol="ETHUSDT",
        leg_side=PositionSide.short,
        reference_price=D("100"),
        requested_capital_pct=D("80"),
    )
    d = engine.evaluate_carry(proposal, acct)
    assert d.reason == RejectReason.risk_too_large


# --------------------------------------------------------------- broker


def test_broker_accrues_funding_and_realizes_pnl() -> None:
    broker = PaperCarryBroker()
    broker.open(CarryLeg.short_perp_long_spot, D("1"), _event(0, "0", perp="100", spot="100"))
    # Collect +0.0001 * notional(100) = 0.01 per settlement, three times.
    for i in range(1, 4):
        broker.accrue_funding(_event(i, "0.0001", perp="100", spot="100"))
    closed = broker.unwind(_event(4, "0", perp="100", spot="100"))
    assert closed.accrued_funding == D("0.03")
    assert closed.basis_pnl == D("0")  # zero basis throughout
    assert closed.fees > 0
    assert closed.net_pnl == closed.accrued_funding - closed.fees
    assert not broker.has_position()


def test_broker_basis_convergence_is_profit_for_short_perp() -> None:
    broker = PaperCarryBroker()
    # Open with perp at +1 premium over spot; exit at parity → basis converges in our favor.
    broker.open(CarryLeg.short_perp_long_spot, D("1"), _event(0, "0", perp="101", spot="100"))
    closed = broker.unwind(_event(1, "0", perp="100", spot="100"))
    assert closed.basis_pnl == D("1")  # (entry_basis 1 - exit_basis 0) * qty 1


def test_broker_enforces_single_position() -> None:
    broker = PaperCarryBroker()
    broker.open(CarryLeg.short_perp_long_spot, D("1"), _event(0, "0"))
    with pytest.raises(ValueError, match="already open"):
        broker.open(CarryLeg.short_perp_long_spot, D("1"), _event(1, "0"))


# --------------------------------------------------------------- runner


def _runner(strategy_cfg: CarryStrategyConfig | None = None) -> CarryRunner:
    return CarryRunner(
        symbol="ETHUSDT",
        strategy=FundingCarryStrategy(strategy_cfg or CarryStrategyConfig(min_settlements=30)),
        risk_engine=RiskEngine(),
        broker=PaperCarryBroker(),
        config=CarryRunConfig(starting_equity=D("100"), trailing_window=90),
    )


def test_runner_opens_holds_and_collects_funding() -> None:
    runner = _runner()
    # 40 warmup settlements (no position yet, below min for an edge until window fills),
    # then sustained strong positive funding → open, then hold and collect.
    events = [_event(i, "0.0002", perp="100", spot="100") for i in range(80)]
    result = runner.run(events)
    assert result.opened == 1
    assert result.held > 0
    assert result.funding_collected > 0
    assert result.ending_equity == result.starting_equity  # still open, nothing realized yet
    # Exactly one open position is held at the end.
    assert runner.broker.has_position()


def test_runner_unwinds_when_funding_collapses() -> None:
    runner = _runner()
    strong = [_event(i, "0.0002", perp="100", spot="100") for i in range(60)]
    # Funding collapses to ~0 → trailing edge decays below the close hurdle → unwind.
    collapse = [_event(60 + i, "0.000001", perp="100", spot="100") for i in range(90)]
    result = runner.run(strong + collapse)
    assert result.opened == 1
    assert result.unwound == 1
    assert not runner.broker.has_position()
    assert result.realized_net_pnl == result.closed[0].net_pnl


def test_runner_records_risk_rejection_and_does_not_open() -> None:
    # Strategy says open, but the risk engine is emergency-stopped → rejected, no position.
    runner = _runner()
    events = [_event(i, "0.0002") for i in range(60)]
    result = runner.run(events, market=MarketConditions(emergency_stop_active=True))
    assert result.opened == 0
    assert result.rejected > 0
    assert result.rejections_by_reason.get("emergency_stop_active", 0) > 0
    assert not runner.broker.has_position()


def test_runner_weak_funding_never_opens() -> None:
    runner = _runner()
    events = [_event(i, "0.000005") for i in range(80)]  # ~0.5%/yr, below 5% open hurdle
    result = runner.run(events)
    assert result.opened == 0
    assert result.no_trade == result.events


# --------------------------------------------------------------- event builder


def _kline(t: datetime, close: str) -> Kline:
    price = D(close)
    return Kline(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        timeframe=Timeframe.h1,
        open_time=t,
        close_time=t + timedelta(milliseconds=Timeframe.h1.milliseconds),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=D("1"),
    )


def test_build_carry_events_aligns_and_skips_unmatched() -> None:
    def t(i: int) -> datetime:
        return _T0 + timedelta(hours=8 * i)

    rates = [
        FundingRate(exchange=Exchange.bybit, symbol="ETHUSDT", funding_time=t(i), rate=D("0.0001"))
        for i in range(3)
    ]
    perp = [_kline(t(0), "101"), _kline(t(1), "102")]  # missing t2
    spot = [_kline(t(0), "100"), _kline(t(1), "100"), _kline(t(2), "100")]
    events = build_carry_events(rates, perp, spot)
    assert len(events) == 2  # t2 has no perp candle → skipped
    assert events[0].perp_price == D("101")
    assert events[0].spot_price == D("100")
