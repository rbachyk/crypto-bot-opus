"""Live demo carry loop: one decision cycle per funding settlement (Gate C live).

Unlike the in-memory paper `CarryRunner` (which replays a historical event list and simulates
funding itself), the demo runner operates on **live** state one step at a time: on each funding
settlement you call :meth:`CarryDemoRunner.step` with the current trailing-funding window and
basis, it runs the same chain — `FundingCarryStrategy` proposes, `RiskEngine.evaluate_carry`
approves, `CarryDemoBroker` places real demo orders — and on demo the **exchange** accrues
funding on the open perp position automatically (we do not simulate it).

:meth:`reconcile` cross-checks the internal carry state against the exchange's two legs
(perp short + spot long must be equal and opposite — a delta-neutral pair) and surfaces any
mismatch so a drift never goes unnoticed.

Deterministic given its inputs; the only I/O is the broker's demo calls. Demo only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.execution.carry_demo_broker import (
    CarryDemoBroker,
    CarryOpenResult,
    CarryUnwindResult,
)
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, CarryRiskProposal, MarketConditions
from crypto_trading_bot.strategies.carry import (
    CarryAction,
    CarryLeg,
    CarryState,
    FundingCarryStrategy,
)

_ZERO = Decimal("0")


@dataclass(frozen=True)
class CarryLegBalance:
    """One leg's reconciled size: what we expect vs what the exchange reports."""

    leg: str  # "perp" | "spot"
    internal_size: Decimal
    exchange_size: Decimal

    @property
    def in_sync(self) -> bool:
        return self.internal_size == self.exchange_size


@dataclass(frozen=True)
class CarryReconcileReport:
    legs: list[CarryLegBalance] = field(default_factory=list)
    delta_neutral: bool = True  # perp and spot legs equal and opposite on the exchange

    @property
    def has_discrepancies(self) -> bool:
        return (not self.delta_neutral) or any(not leg.in_sync for leg in self.legs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "delta_neutral": self.delta_neutral,
            "has_discrepancies": self.has_discrepancies,
            "legs": [
                {
                    "leg": leg.leg,
                    "internal_size": str(leg.internal_size),
                    "exchange_size": str(leg.exchange_size),
                    "in_sync": leg.in_sync,
                }
                for leg in self.legs
            ],
        }


@dataclass(frozen=True)
class CarryStepResult:
    action: str  # the strategy's CarryAction
    opened: CarryOpenResult | None = None
    unwound: CarryUnwindResult | None = None
    rejected_reason: str | None = None
    detail: str = ""


def _leg_to_side(leg: CarryLeg) -> Any:
    from crypto_trading_bot.domain.enums import PositionSide

    return PositionSide.short if leg == CarryLeg.short_perp_long_spot else PositionSide.long


class CarryDemoRunner:
    """One decision cycle per funding settlement, driving the demo broker. Demo only."""

    def __init__(
        self,
        *,
        symbol: str,
        strategy: FundingCarryStrategy,
        risk_engine: RiskEngine,
        broker: CarryDemoBroker,
        bot_instance_id: str = "opus",
    ) -> None:
        self.symbol = symbol
        self.strategy = strategy
        self.risk_engine = risk_engine
        self.broker = broker
        self.bot_instance_id = bot_instance_id

    def step(
        self,
        state: CarryState,
        *,
        account: AccountState,
        perp_price: Decimal,
        market: MarketConditions | None = None,
        emergency_stop_active: bool = False,
    ) -> CarryStepResult:
        """Run one strategy → risk → broker cycle for the current funding settlement."""
        proposal = self.strategy.propose(state)

        if proposal.action == CarryAction.open_carry and not self.broker.has_position():
            if proposal.leg is None:
                return CarryStepResult(action=str(proposal.action), detail="no leg on proposal")
            risk = self.risk_engine.evaluate_carry(
                CarryRiskProposal(
                    symbol=self.symbol,
                    leg_side=_leg_to_side(proposal.leg),
                    reference_price=perp_price,
                    strategy_name=self.strategy.name,
                ),
                account,
                market=market,
            )
            if not risk.approved or risk.approved_quantity is None:
                return CarryStepResult(
                    action=str(proposal.action),
                    rejected_reason=risk.reason.value if risk.reason else "unknown",
                    detail=risk.detail,
                )
            opened = self.broker.open_carry(
                proposal.leg, risk.approved_quantity, emergency_stop_active=emergency_stop_active
            )
            return CarryStepResult(action=str(proposal.action), opened=opened)

        if proposal.action == CarryAction.unwind and self.broker.has_position():
            unwound = self.broker.unwind_carry()
            return CarryStepResult(action=str(proposal.action), unwound=unwound)

        # hold (funding accrues on the exchange) / no_trade → no order this step.
        return CarryStepResult(action=str(proposal.action), detail=proposal.rationale)

    def reconcile(self) -> CarryReconcileReport:
        """Compare internal carry state to the exchange's two legs. Demo only."""
        leg = self.broker.open_leg
        qty = self.broker.open_quantity if self.broker.has_position() else _ZERO

        # Expected per-leg sizes from internal state.
        if leg == CarryLeg.long_perp_short_spot:
            expected_perp_long, expected_spot_long = qty, _ZERO
            expected_perp_short, expected_spot_short = _ZERO, qty
        else:  # short_perp_long_spot or flat (qty == 0)
            expected_perp_long, expected_spot_long = _ZERO, qty
            expected_perp_short, expected_spot_short = qty, _ZERO

        perp_pos = self.broker.perp_client.get_positions(symbol=self.symbol)
        perp_size = sum((p.size for p in perp_pos if p.is_open), _ZERO)
        spot_size = _ZERO
        if self.broker.spot_client is not None:
            spot_pos = self.broker.spot_client.get_positions(symbol=self.symbol)
            spot_size = sum((p.size for p in spot_pos if p.is_open), _ZERO)
        else:
            spot_size = qty  # simulated spot leg mirrors internal exactly

        internal_perp = expected_perp_long + expected_perp_short
        internal_spot = expected_spot_long + expected_spot_short
        legs = [
            CarryLegBalance("perp", internal_perp, perp_size),
            CarryLegBalance("spot", internal_spot, spot_size),
        ]
        # On the exchange the two legs of a delta-neutral carry must be equal in size.
        delta_neutral = perp_size == spot_size
        return CarryReconcileReport(legs=legs, delta_neutral=delta_neutral)
