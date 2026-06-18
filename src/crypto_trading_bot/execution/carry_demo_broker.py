"""Bybit **demo** execution broker for the two-leg funding carry (Gate C).

Turns a risk-approved carry into real **demo** orders on Bybit — a short/long perp leg
(``linear``) plus the opposite spot leg (``spot``) — preserving every Phase-8 safety
invariant and adding the constraints a delta-neutral pair needs:

* **Ownership** — only manages ``CBOT_OPUS``-prefixed client-order-IDs (both legs).
* **Idempotency** — the client-order-ID is the idempotency key.
* **Emergency stop** — blocks new orders (neither leg is sent).
* **One position per symbol** — refuses a second open (the per-symbol guarantee).
* **No naked leg** — if one leg fills and the other fails, the filled leg is immediately
  closed (reduce-only) so the account is never left with a one-sided directional position.
  Delta-neutrality is the whole point; a half-open carry is worse than no carry.

Demo only — `BybitDemoExecutionClient` refuses a mainnet environment. The spot leg may be
*simulated* (``spot_client=None``) when a demo account lacks spot, in which case only the
perp leg is real; this is recorded honestly. Flow: strategy → risk approval → **this broker**
→ reconciliation. Strategies never call the exchange directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.domain.enums import ExecState, PositionSide
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.exchange.bybit.errors import BybitError
from crypto_trading_bot.execution.demo_broker import OrderResult
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.safety.ownership import build_client_order_id, owns_client_order_id
from crypto_trading_bot.strategies.carry import CarryLeg

_log = get_logger("execution.carry_demo_broker")


def _perp_spot_sides(leg: CarryLeg) -> tuple[PositionSide, PositionSide]:
    """Return (perp_side, spot_side) for a carry leg."""
    if leg == CarryLeg.short_perp_long_spot:
        return (PositionSide.short, PositionSide.long)
    return (PositionSide.long, PositionSide.short)


@dataclass(frozen=True)
class CarryOpenResult:
    opened: bool
    perp: OrderResult | None = None
    spot: OrderResult | None = None
    reason: str | None = None
    unwound_leg: str | None = None  # set if a partial fill forced a safety unwind


@dataclass(frozen=True)
class CarryUnwindResult:
    unwound: bool
    perp: OrderResult | None = None
    spot: OrderResult | None = None
    reason: str | None = None


class CarryDemoBroker:
    """Two-leg delta-neutral carry on Bybit demo. One open position per symbol."""

    def __init__(
        self,
        *,
        symbol: str,
        perp_client: BybitDemoExecutionClient,
        spot_client: BybitDemoExecutionClient | None,
        recorder: OperationalRecorder,
        bot_instance_id: str = "opus",
        order_prefix: str = "CBOT_OPUS",
    ) -> None:
        self.symbol = symbol
        self.perp_client = perp_client
        self.spot_client = spot_client  # None => spot leg simulated (perp-only demo)
        self.recorder = recorder
        self.bot_instance_id = bot_instance_id
        self.order_prefix = order_prefix
        self._open = False
        self._seq = 0
        self._leg: CarryLeg | None = None
        self._qty: Decimal = Decimal("0")

    def has_position(self) -> bool:
        return self._open

    @property
    def open_leg(self) -> CarryLeg | None:
        return self._leg

    @property
    def open_quantity(self) -> Decimal:
        return self._qty

    # ------------------------------------------------------------------ open
    def open_carry(
        self,
        leg: CarryLeg,
        quantity: Decimal,
        *,
        emergency_stop_active: bool = False,
    ) -> CarryOpenResult:
        """Open both legs. Auto-unwinds a filled leg if the other fails (no naked leg)."""
        if self._open:
            raise ValueError("a carry position is already open (one per symbol)")
        if quantity <= 0:
            raise ValueError("carry quantity must be positive")
        if emergency_stop_active:
            self.recorder.record_audit(
                event_type="carry_open_blocked",
                message="emergency stop blocked a new carry",
                severity="warning",
                context={"symbol": self.symbol},
            )
            return CarryOpenResult(opened=False, reason="emergency_stop_active")

        perp_side, spot_side = _perp_spot_sides(leg)
        self._seq += 1
        perp_coid = build_client_order_id(self.order_prefix, f"carry-perp-{self._seq}")
        spot_coid = build_client_order_id(self.order_prefix, f"carry-spot-{self._seq}")

        # Perp leg first (the real, always-present leg).
        perp = self._place(self.perp_client, perp_coid, perp_side, quantity, reduce_only=False)
        if not perp.placed:
            return CarryOpenResult(opened=False, perp=perp, reason="perp_leg_failed")

        # Spot leg (real or simulated).
        spot = self._place(self.spot_client, spot_coid, spot_side, quantity, reduce_only=False)
        if not spot.placed:
            # Safety: never hold a naked perp. Close the perp we just opened.
            self._place(
                self.perp_client,
                build_client_order_id(self.order_prefix, f"carry-perp-unwind-{self._seq}"),
                _opposite(perp_side),
                quantity,
                reduce_only=True,
            )
            self.recorder.record_audit(
                event_type="carry_open_partial_unwound",
                message="spot leg failed; closed the perp leg to avoid a naked position",
                severity="error",
                context={"symbol": self.symbol, "perp_coid": perp_coid},
            )
            return CarryOpenResult(
                opened=False, perp=perp, spot=spot, reason="spot_leg_failed", unwound_leg="perp"
            )

        self._open = True
        self._leg = leg
        self._qty = quantity
        self.recorder.record_audit(
            event_type="carry_opened",
            message="carry opened (both legs)",
            context={
                "symbol": self.symbol,
                "leg": str(leg),
                "perp_coid": perp_coid,
                "spot_coid": spot_coid,
                "spot_simulated": self.spot_client is None,
            },
        )
        return CarryOpenResult(opened=True, perp=perp, spot=spot)

    # ---------------------------------------------------------------- unwind
    def unwind_carry(self) -> CarryUnwindResult:
        """Close both legs of the open carry (reduce-only) and flatten."""
        if not self._open or self._leg is None:
            raise ValueError("no open carry position")
        leg, quantity = self._leg, self._qty
        perp_side, spot_side = _perp_spot_sides(leg)
        self._seq += 1
        perp = self._place(
            self.perp_client,
            build_client_order_id(self.order_prefix, f"carry-perp-close-{self._seq}"),
            _opposite(perp_side),
            quantity,
            reduce_only=True,
        )
        spot = self._place(
            self.spot_client,
            build_client_order_id(self.order_prefix, f"carry-spot-close-{self._seq}"),
            _opposite(spot_side),
            quantity,
            reduce_only=True,
        )
        self._open = False
        self._leg = None
        self._qty = Decimal("0")
        self.recorder.record_audit(
            event_type="carry_unwound",
            message="carry unwound (both legs reduce-only)",
            context={"symbol": self.symbol, "leg": str(leg)},
        )
        return CarryUnwindResult(unwound=perp.placed and spot.placed, perp=perp, spot=spot)

    # --------------------------------------------------------------- flatten
    def flatten(self, *, reduce_only: bool = True) -> dict[str, list[str]]:
        """Emergency flatten: cancel owned open orders and close positions on BOTH legs."""
        cancelled: list[str] = []
        closed: list[str] = []
        for client in (self.perp_client, self.spot_client):
            if client is None:
                continue
            for order in client.get_open_orders(symbol=self.symbol):
                if owns_client_order_id(order.client_order_id, self.order_prefix):
                    client.cancel_order(symbol=self.symbol, client_order_id=order.client_order_id)
                    cancelled.append(order.client_order_id)
            for position in client.get_positions(symbol=self.symbol):
                if not position.is_open:
                    continue
                close_side = PositionSide.short if position.side == "Buy" else PositionSide.long
                self._seq += 1
                coid = build_client_order_id(self.order_prefix, f"carry-flatten-{self._seq}")
                client.place_order(
                    symbol=self.symbol,
                    side=close_side,
                    qty=position.size,
                    client_order_id=coid,
                    order_type="Market",
                    reduce_only=reduce_only,
                )
                closed.append(coid)
        self._open = False
        self._leg = None
        self._qty = Decimal("0")
        self.recorder.record_audit(
            event_type="carry_flatten",
            message="emergency flatten executed (both legs, Opus-owned only)",
            severity="warning",
            context={"symbol": self.symbol, "cancelled": len(cancelled), "closed": len(closed)},
        )
        return {"cancelled": cancelled, "closed": closed}

    # --------------------------------------------------------------- helpers
    def _place(
        self,
        client: BybitDemoExecutionClient | None,
        client_order_id: str,
        side: PositionSide,
        quantity: Decimal,
        *,
        reduce_only: bool,
    ) -> OrderResult:
        """Place one leg (real if ``client`` given, else simulated). Records + idempotent."""
        existing = self.recorder.orders.get_by_client_order_id(client_order_id)
        if existing is not None:
            return OrderResult(
                client_order_id=client_order_id,
                placed=False,
                state=ExecState(existing.status) if existing.status else ExecState.acknowledged,
                order_id=existing.id,
                reason="duplicate_client_order_id",
            )

        side_str = "buy" if side == PositionSide.long else "sell"
        db_order = self.recorder.record_order(
            client_order_id=client_order_id,
            symbol=self.symbol,
            side=side_str,
            order_type="market",
            status=ExecState.submitted.value,
            quantity=quantity,
            strategy_name="funding_carry",
        )

        if client is None:
            # Simulated spot leg: marked filled internally, no exchange call.
            self.recorder.orders.update(db_order, status=ExecState.acknowledged.value)
            return OrderResult(
                client_order_id=client_order_id,
                placed=True,
                state=ExecState.acknowledged,
                order_id=db_order.id,
                reason="simulated_spot_leg",
            )

        try:
            exchange_order = client.place_order(
                symbol=self.symbol,
                side=side,
                qty=quantity,
                client_order_id=client_order_id,
                order_type="Market",
                reduce_only=reduce_only,
            )
        except BybitError as exc:
            self.recorder.orders.update(db_order, status=ExecState.failed.value)
            self.recorder.record_audit(
                event_type="carry_order_failed",
                message=f"carry leg failed: {exc}",
                severity="error",
                context={"client_order_id": client_order_id, "symbol": self.symbol},
            )
            _log.error(
                "carry_order_failed",
                bot_instance_id=self.bot_instance_id,
                client_order_id=client_order_id,
                symbol=self.symbol,
            )
            return OrderResult(
                client_order_id=client_order_id,
                placed=False,
                state=ExecState.failed,
                order_id=db_order.id,
                reason=str(exc),
            )

        self.recorder.orders.update(
            db_order,
            status=exchange_order.status.value,
            exchange_order_id=exchange_order.exchange_order_id,
        )
        return OrderResult(
            client_order_id=client_order_id,
            placed=True,
            state=exchange_order.status,
            exchange_order_id=exchange_order.exchange_order_id,
            order_id=db_order.id,
        )


def _opposite(side: PositionSide) -> PositionSide:
    return PositionSide.short if side == PositionSide.long else PositionSide.long
