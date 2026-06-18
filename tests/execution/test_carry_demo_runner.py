"""CarryDemoRunner: live step decisions (open/hold/unwind/reject) + two-leg reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.domain.market_data import Exchange, FundingRate
from crypto_trading_bot.exchange.bybit.mapper import ExchangePosition
from crypto_trading_bot.execution.carry_demo_broker import CarryDemoBroker
from crypto_trading_bot.execution.carry_demo_runner import CarryDemoRunner
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions
from crypto_trading_bot.strategies.carry import CarryStrategyConfig, FundingCarryStrategy
from tests.execution.fakes import FakeDemoClient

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


def _runner(session: Session, perp: FakeDemoClient, spot: FakeDemoClient | None) -> CarryDemoRunner:
    recorder = OperationalRecorder(session, trading_mode="bybit_demo")
    broker = CarryDemoBroker(
        symbol="ETHUSDT",
        perp_client=perp,  # type: ignore[arg-type]
        spot_client=spot,  # type: ignore[arg-type]
        recorder=recorder,
    )
    return CarryDemoRunner(
        symbol="ETHUSDT",
        strategy=FundingCarryStrategy(CarryStrategyConfig(min_settlements=30)),
        risk_engine=RiskEngine(),
        broker=broker,
    )


def _state(rate: str, *, n: int = 60, position_open: bool = False):
    from crypto_trading_bot.strategies.carry import CarryState

    return CarryState(
        recent_funding=_funding(n, rate), basis_bps=D("5"), position_open=position_open
    )


def test_step_opens_on_strong_funding(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    res = runner.step(_state("0.0002"), account=AccountState.fresh(D("100")), perp_price=D("100"))
    assert res.action == "open_carry"
    assert res.opened is not None and res.opened.opened is True
    assert runner.broker.has_position()
    assert len(perp.placed) == 1 and len(spot.placed) == 1


def test_step_rejected_by_risk_does_not_open(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    res = runner.step(
        _state("0.0002"),
        account=AccountState.fresh(D("100")),
        perp_price=D("100"),
        market=MarketConditions(emergency_stop_active=True),
    )
    assert res.action == "open_carry"
    assert res.rejected_reason == "emergency_stop_active"
    assert not runner.broker.has_position()
    assert perp.placed == []


def test_step_holds_without_orders(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    # Open first.
    runner.step(_state("0.0002"), account=AccountState.fresh(D("100")), perp_price=D("100"))
    perp.placed.clear()
    spot.placed.clear()
    # Edge still strong + position open → hold, no new orders.
    res = runner.step(
        _state("0.0002", position_open=True),
        account=AccountState.fresh(D("100")),
        perp_price=D("100"),
    )
    assert res.action == "hold"
    assert perp.placed == [] and spot.placed == []
    assert runner.broker.has_position()


def test_step_unwinds_when_edge_decays(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    runner.step(_state("0.0002"), account=AccountState.fresh(D("100")), perp_price=D("100"))
    res = runner.step(
        _state("0.000001", position_open=True),
        account=AccountState.fresh(D("100")),
        perp_price=D("100"),
    )
    assert res.action == "unwind"
    assert res.unwound is not None and res.unwound.unwound is True
    assert not runner.broker.has_position()


def test_reconcile_in_sync_when_legs_match(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    runner.step(_state("0.0002"), account=AccountState.fresh(D("100")), perp_price=D("100"))
    qty = runner.broker.open_quantity
    perp.positions = [_pos("Sell", qty)]
    spot.positions = [_pos("Buy", qty)]
    report = runner.reconcile()
    assert not report.has_discrepancies
    assert report.delta_neutral


def test_reconcile_flags_a_naked_leg(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    runner = _runner(session, perp, spot)
    runner.step(_state("0.0002"), account=AccountState.fresh(D("100")), perp_price=D("100"))
    qty = runner.broker.open_quantity
    perp.positions = [_pos("Sell", qty)]
    spot.positions = []  # spot leg vanished on the exchange → not delta-neutral
    report = runner.reconcile()
    assert report.has_discrepancies
    assert not report.delta_neutral


def _pos(side: str, size: Decimal) -> ExchangePosition:
    return ExchangePosition(
        symbol="ETHUSDT", side=side, size=size, entry_price=D("100"), unrealized_pnl=D("0")
    )
