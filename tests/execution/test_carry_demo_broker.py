"""CarryDemoBroker: two-leg open/unwind, no-naked-leg safety, ownership, idempotency, flatten."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import Order
from crypto_trading_bot.exchange.bybit.mapper import ExchangePosition
from crypto_trading_bot.execution.carry_demo_broker import CarryDemoBroker
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.strategies.carry import CarryLeg
from tests.execution.fakes import FakeDemoClient

D = Decimal


def _broker(session: Session, perp: FakeDemoClient, spot: FakeDemoClient | None) -> CarryDemoBroker:
    recorder = OperationalRecorder(session, trading_mode="bybit_demo")
    return CarryDemoBroker(
        symbol="ETHUSDT",
        perp_client=perp,  # type: ignore[arg-type]
        spot_client=spot,  # type: ignore[arg-type]
        recorder=recorder,
    )


def _orders(session: Session) -> list[Order]:
    return list(session.scalars(select(Order)).all())


def test_open_places_both_legs_with_opposite_sides(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    broker = _broker(session, perp, spot)
    res = broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    assert res.opened is True
    assert broker.has_position()
    assert len(perp.placed) == 1 and len(spot.placed) == 1
    # Both legs persisted under CBOT_OPUS with opposite sides (perp sell, spot buy).
    by_coid = {o.client_order_id: o for o in _orders(session)}
    assert all(c.startswith("CBOT_OPUS") for c in by_coid)
    perp_order = next(o for o in by_coid.values() if "perp" in o.client_order_id)
    spot_order = next(o for o in by_coid.values() if "spot" in o.client_order_id)
    assert perp_order.side == "sell"
    assert spot_order.side == "buy"


def test_reverse_leg_inverts_sides(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    broker = _broker(session, perp, spot)
    broker.open_carry(CarryLeg.long_perp_short_spot, D("0.1"))
    by_coid = {o.client_order_id: o for o in _orders(session)}
    perp_order = next(o for o in by_coid.values() if "perp" in o.client_order_id)
    spot_order = next(o for o in by_coid.values() if "spot" in o.client_order_id)
    assert perp_order.side == "buy"
    assert spot_order.side == "sell"


def test_emergency_stop_sends_nothing(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    broker = _broker(session, perp, spot)
    res = broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"), emergency_stop_active=True)
    assert res.opened is False and res.reason == "emergency_stop_active"
    assert perp.placed == [] and spot.placed == []
    assert not broker.has_position()


def test_spot_leg_failure_unwinds_the_perp_leg(session: Session) -> None:
    # The crucial safety behavior: a half-open carry must never be left naked.
    perp, spot = FakeDemoClient(), FakeDemoClient()
    spot.fail_place = True
    broker = _broker(session, perp, spot)
    res = broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    assert res.opened is False
    assert res.reason == "spot_leg_failed"
    assert res.unwound_leg == "perp"
    assert not broker.has_position()
    # Perp was opened (sell) then immediately closed (a reduce-only buy) → two perp calls.
    assert len(perp.placed) == 2


def test_perp_leg_failure_opens_nothing(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    perp.fail_place = True
    broker = _broker(session, perp, spot)
    res = broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    assert res.opened is False and res.reason == "perp_leg_failed"
    assert spot.placed == []  # spot never attempted when perp fails first
    assert not broker.has_position()


def test_single_position_guarantee(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    broker = _broker(session, perp, spot)
    broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    with pytest.raises(ValueError, match="already open"):
        broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))


def test_unwind_closes_both_legs_reduce_only(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    broker = _broker(session, perp, spot)
    broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    res = broker.unwind_carry()
    assert res.unwound is True
    assert not broker.has_position()
    assert len(perp.placed) == 2 and len(spot.placed) == 2  # open + close each leg


def test_simulated_spot_leg_when_no_spot_client(session: Session) -> None:
    perp = FakeDemoClient()
    broker = _broker(session, perp, None)  # spot leg simulated
    res = broker.open_carry(CarryLeg.short_perp_long_spot, D("0.1"))
    assert res.opened is True
    assert res.spot is not None and res.spot.reason == "simulated_spot_leg"
    assert len(perp.placed) == 1  # only the perp leg hit the exchange
    # The simulated spot order is still recorded for the audit trail.
    assert any("spot" in o.client_order_id for o in _orders(session))


def test_flatten_closes_positions_on_both_legs(session: Session) -> None:
    perp, spot = FakeDemoClient(), FakeDemoClient()
    perp.positions = [
        ExchangePosition(
            symbol="ETHUSDT",
            side="Sell",
            size=D("0.1"),
            entry_price=D("2000"),
            unrealized_pnl=D("0"),
        )
    ]
    spot.positions = [
        ExchangePosition(
            symbol="ETHUSDT",
            side="Buy",
            size=D("0.1"),
            entry_price=D("2000"),
            unrealized_pnl=D("0"),
        )
    ]
    broker = _broker(session, perp, spot)
    out = broker.flatten()
    assert len(out["closed"]) == 2  # one close order per leg
    # Perp short closed with a buy; spot long closed with a sell (both reduce-only flatten).
    assert perp.placed and spot.placed
    assert not broker.has_position()
