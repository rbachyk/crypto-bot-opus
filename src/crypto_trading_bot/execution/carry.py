"""Paper carry execution: a two-leg delta-neutral broker + a runner over funding events.

Phase-6-style **paper** execution for the funding carry. No real orders are placed. A carry
holds a delta-neutral pair (short perp + long spot, or the reverse) and earns funding each
settlement; its P&L = accrued funding + basis convergence on unwind - transaction costs.

The flow preserves the project's authority chain — **strategy proposes, the deterministic
risk engine approves, the broker executes**:

* :class:`FundingCarryStrategy` returns a :class:`CarryProposal` (open/hold/unwind/no_trade);
* the :class:`RiskEngine` sizes/approves an ``open_carry`` via ``evaluate_carry`` — the broker
  never opens without an approved :class:`RiskDecision`;
* :class:`PaperCarryBroker` holds **at most one** carry position per symbol (the
  one-position-per-symbol guarantee), accrues funding, and realizes P&L on unwind.

All money/price/quantity values are :class:`decimal.Decimal`. Deterministic, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.funding_carry import FundingCarryConfig
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, CarryRiskProposal, MarketConditions
from crypto_trading_bot.serialization import decimal_str
from crypto_trading_bot.strategies.carry import (
    CarryAction,
    CarryLeg,
    CarryState,
    FundingCarryStrategy,
)

_ZERO = Decimal("0")


@dataclass(frozen=True)
class CarryEvent:
    """One funding settlement with the executable perp/spot prices at that moment."""

    funding_time: datetime
    rate: Decimal
    perp_price: Decimal
    spot_price: Decimal

    @property
    def basis_bps(self) -> Decimal:
        return (self.perp_price - self.spot_price) / self.spot_price * Decimal("10000")


@dataclass
class CarryPositionState:
    """An open delta-neutral carry position (in-memory; one per symbol)."""

    leg: CarryLeg
    quantity: Decimal  # units of the underlying on each leg
    entry_perp: Decimal
    entry_spot: Decimal
    opened_at: datetime
    accrued_funding: Decimal = _ZERO
    fees_paid: Decimal = _ZERO
    settlements_held: int = 0

    @property
    def entry_basis(self) -> Decimal:
        return self.entry_perp - self.entry_spot

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.entry_perp


@dataclass(frozen=True)
class ClosedCarry:
    """After-cost economics of a closed carry position."""

    leg: CarryLeg
    quantity: Decimal
    entry_perp: Decimal
    entry_spot: Decimal
    exit_perp: Decimal
    exit_spot: Decimal
    accrued_funding: Decimal
    basis_pnl: Decimal
    fees: Decimal
    net_pnl: Decimal
    settlements_held: int
    opened_at: datetime
    closed_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "leg": str(self.leg),
            "quantity": decimal_str(self.quantity),
            "accrued_funding": decimal_str(self.accrued_funding),
            "basis_pnl": decimal_str(self.basis_pnl),
            "fees": decimal_str(self.fees),
            "net_pnl": decimal_str(self.net_pnl),
            "settlements_held": self.settlements_held,
            "opened_at": self.opened_at.isoformat(),
            "closed_at": self.closed_at.isoformat(),
        }


def build_carry_events(rates: Any, perp_klines: Any, spot_klines: Any) -> list[CarryEvent]:
    """Align funding settlements with perp & spot closes at the settlement timestamp.

    Mirrors ``analytics.basis_carry.build_basis_points``: a settlement is kept only when both
    a perp and a spot candle open exactly at the funding time. Pure (no I/O).
    """
    perp_by_time = {k.open_time: k.close for k in perp_klines}
    spot_by_time = {k.open_time: k.close for k in spot_klines}
    events: list[CarryEvent] = []
    for r in sorted(rates, key=lambda x: x.funding_time):
        perp = perp_by_time.get(r.funding_time)
        spot = spot_by_time.get(r.funding_time)
        if perp is None or spot is None or spot <= 0:
            continue
        events.append(
            CarryEvent(funding_time=r.funding_time, rate=r.rate, perp_price=perp, spot_price=spot)
        )
    return events


def _funding_sign(leg: CarryLeg) -> Decimal:
    """+1 if the position collects positive funding (short perp), -1 otherwise."""
    return Decimal(1) if leg == CarryLeg.short_perp_long_spot else Decimal(-1)


def _basis_sign(leg: CarryLeg) -> Decimal:
    """short-perp/long-spot earns (entry_basis - exit_basis); the reverse earns the negative."""
    return Decimal(1) if leg == CarryLeg.short_perp_long_spot else Decimal(-1)


class PaperCarryBroker:
    """Simulated delta-neutral carry book — one open position per symbol, no real orders."""

    def __init__(self, *, cost_model: FundingCarryConfig | None = None) -> None:
        self.cost_model = cost_model or FundingCarryConfig()
        self._position: CarryPositionState | None = None

    def has_position(self) -> bool:
        return self._position is not None

    @property
    def position(self) -> CarryPositionState | None:
        return self._position

    def _leg_open_close_fee(self, notional: Decimal) -> Decimal:
        """Cost to open (or close) BOTH legs once = per_fill_rate * legs * notional."""
        return self.cost_model.per_fill_rate * Decimal(self.cost_model.legs) * notional

    def open(self, leg: CarryLeg, quantity: Decimal, event: CarryEvent) -> CarryPositionState:
        """Open a carry position; charges the entry fee on both legs. Enforces single position."""
        if self._position is not None:
            raise ValueError("a carry position is already open (one per symbol)")
        if quantity <= 0:
            raise ValueError("carry quantity must be positive")
        notional = quantity * event.perp_price
        pos = CarryPositionState(
            leg=leg,
            quantity=quantity,
            entry_perp=event.perp_price,
            entry_spot=event.spot_price,
            opened_at=event.funding_time,
            fees_paid=self._leg_open_close_fee(notional),
        )
        self._position = pos
        return pos

    def accrue_funding(self, event: CarryEvent) -> Decimal:
        """Collect one settlement of funding on the open position. Returns the amount."""
        pos = self._require_position()
        income = _funding_sign(pos.leg) * event.rate * (pos.quantity * event.perp_price)
        pos.accrued_funding += income
        pos.settlements_held += 1
        return income

    def unwind(self, event: CarryEvent) -> ClosedCarry:
        """Close both legs, realize basis P&L and exit fees, and flatten the book."""
        pos = self._require_position()
        exit_basis = event.perp_price - event.spot_price
        basis_pnl = _basis_sign(pos.leg) * pos.quantity * (pos.entry_basis - exit_basis)
        exit_fee = self._leg_open_close_fee(pos.quantity * event.perp_price)
        total_fees = pos.fees_paid + exit_fee
        net = pos.accrued_funding + basis_pnl - total_fees
        closed = ClosedCarry(
            leg=pos.leg,
            quantity=pos.quantity,
            entry_perp=pos.entry_perp,
            entry_spot=pos.entry_spot,
            exit_perp=event.perp_price,
            exit_spot=event.spot_price,
            accrued_funding=pos.accrued_funding,
            basis_pnl=basis_pnl,
            fees=total_fees,
            net_pnl=net,
            settlements_held=pos.settlements_held,
            opened_at=pos.opened_at,
            closed_at=event.funding_time,
        )
        self._position = None
        return closed

    def _require_position(self) -> CarryPositionState:
        if self._position is None:
            raise ValueError("no open carry position")
        return self._position


@dataclass(frozen=True)
class CarryRunConfig:
    starting_equity: Decimal = Decimal("100")
    trailing_window: int = 90  # settlements fed to the strategy as the trailing edge


@dataclass
class CarryRunResult:
    symbol: str
    events: int = 0
    opened: int = 0
    held: int = 0
    unwound: int = 0
    no_trade: int = 0
    rejected: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)
    funding_collected: Decimal = _ZERO
    fees_paid: Decimal = _ZERO
    realized_net_pnl: Decimal = _ZERO
    starting_equity: Decimal = Decimal("100")
    ending_equity: Decimal = Decimal("100")
    closed: list[ClosedCarry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "events": self.events,
            "opened": self.opened,
            "held": self.held,
            "unwound": self.unwound,
            "no_trade": self.no_trade,
            "rejected": self.rejected,
            "rejections_by_reason": dict(self.rejections_by_reason),
            "funding_collected": decimal_str(self.funding_collected),
            "fees_paid": decimal_str(self.fees_paid),
            "realized_net_pnl": decimal_str(self.realized_net_pnl),
            "starting_equity": decimal_str(self.starting_equity),
            "ending_equity": decimal_str(self.ending_equity),
            "closed_trades": [c.to_dict() for c in self.closed],
        }


class CarryRunner:
    """Drives a funding-event stream through strategy -> risk -> paper carry broker."""

    def __init__(
        self,
        *,
        symbol: str,
        strategy: FundingCarryStrategy,
        risk_engine: RiskEngine,
        broker: PaperCarryBroker,
        config: CarryRunConfig | None = None,
    ) -> None:
        self.symbol = symbol
        self.strategy = strategy
        self.risk_engine = risk_engine
        self.broker = broker
        self.config = config or CarryRunConfig()

    def run(
        self, events: list[CarryEvent], *, market: MarketConditions | None = None
    ) -> CarryRunResult:
        """Process events in order; returns an observable summary (also usable without a DB)."""
        from crypto_trading_bot.domain.market_data import Exchange, FundingRate

        cfg = self.config
        result = CarryRunResult(
            symbol=self.symbol,
            starting_equity=cfg.starting_equity,
            ending_equity=cfg.starting_equity,
        )
        equity = cfg.starting_equity
        window: list[FundingRate] = []

        for event in events:
            result.events += 1
            state = CarryState(
                recent_funding=list(window),
                basis_bps=event.basis_bps,
                position_open=self.broker.has_position(),
            )
            proposal = self.strategy.propose(state)

            if proposal.action == CarryAction.open_carry and not self.broker.has_position():
                self._try_open(proposal.leg, event, equity, result, market)
            elif proposal.action == CarryAction.hold and self.broker.has_position():
                income = self.broker.accrue_funding(event)
                result.funding_collected += income
                result.held += 1
            elif proposal.action == CarryAction.unwind and self.broker.has_position():
                income = self.broker.accrue_funding(event)
                result.funding_collected += income
                closed = self.broker.unwind(event)
                equity += closed.net_pnl
                result.realized_net_pnl += closed.net_pnl
                result.fees_paid += closed.fees
                result.unwound += 1
                result.closed.append(closed)
            else:
                result.no_trade += 1

            # Append this settlement to the trailing window AFTER deciding on it.
            window.append(
                FundingRate(
                    exchange=Exchange.bybit,
                    symbol=self.symbol,
                    funding_time=event.funding_time,
                    rate=event.rate,
                )
            )
            if len(window) > cfg.trailing_window:
                window = window[-cfg.trailing_window :]

        result.ending_equity = equity
        return result

    def _try_open(
        self,
        leg: CarryLeg | None,
        event: CarryEvent,
        equity: Decimal,
        result: CarryRunResult,
        market: MarketConditions | None,
    ) -> None:
        side = PositionSide.short if leg == CarryLeg.short_perp_long_spot else PositionSide.long
        account = AccountState(
            equity=equity,
            available_balance=equity,
            open_positions=1 if self.broker.has_position() else 0,
        )
        proposal = CarryRiskProposal(
            symbol=self.symbol,
            leg_side=side,
            reference_price=event.perp_price,
            strategy_name=self.strategy.name,
        )
        decision = self.risk_engine.evaluate_carry(proposal, account, market=market)
        if not decision.approved:
            result.rejected += 1
            reason = decision.reason.value if decision.reason else "unknown"
            result.rejections_by_reason[reason] = result.rejections_by_reason.get(reason, 0) + 1
            return
        assert leg is not None and decision.approved_quantity is not None
        self.broker.open(leg, decision.approved_quantity, event)
        result.opened += 1
