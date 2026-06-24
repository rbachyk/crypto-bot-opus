"""Simulated broker — conservative internal fills and position lifecycle.

This is **simulated execution only**. It places no real orders, contacts no
exchange, and requires no API credentials. Fill prices are always *adverse* (via
the shared conservative cost model), and an intrabar candle that touches BOTH the
stop and the target is resolved to the **stop** (worst case) — never the favorable
outcome. Single position at a time.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.models import ExitReason
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.exit_policy import NO_MANAGEMENT, ExitPolicy
from crypto_trading_bot.execution.models import (
    ClosedEconomics,
    ExitResolution,
    OrderIntent,
    SimPosition,
)


class SimulatedBroker:
    def __init__(
        self,
        cost_model: ConservativeCostModel | None = None,
        *,
        max_holding_bars: int | None = None,
        exit_policy: ExitPolicy | None = None,
    ) -> None:
        self.cost_model = cost_model or ConservativeCostModel()
        self.max_holding_bars = max_holding_bars
        # Trade management (trailing / fee-adjusted breakeven). Default = none (fixed stop+target).
        self.exit_policy = exit_policy or NO_MANAGEMENT
        self.position: SimPosition | None = None

    def has_position(self) -> bool:
        return self.position is not None

    # ------------------------------------------------------------------ entry
    def open_position(self, intent: OrderIntent, *, bar_index: int, when: datetime) -> SimPosition:
        if self.position is not None:
            raise RuntimeError("a position is already open")
        is_buy = intent.side == PositionSide.long
        entry_ref = intent.reference_price
        entry_fill = self.cost_model.fill_price(entry_ref, is_buy=is_buy)
        risk_per_unit = abs(entry_ref - intent.stop_loss)
        planned_rr = (
            abs(intent.take_profit - entry_ref) / risk_per_unit
            if intent.take_profit is not None and risk_per_unit > 0
            else Decimal("0")
        )
        position = SimPosition(
            side=intent.side,
            quantity=intent.quantity,
            entry_ref=entry_ref,
            entry_fill=entry_fill,
            stop=intent.stop_loss,
            target=intent.take_profit,
            risk_per_unit=risk_per_unit,
            planned_rr=planned_rr,
            entry_index=bar_index,
            entry_time=when,
            client_order_id=intent.client_order_id,
            strategy_name=intent.strategy_name,
            high_water=entry_ref,  # no favourable excursion yet
        )
        self.position = position
        return position

    def update_high_water(self, candle: Kline) -> None:
        """Advance the favourable high-water mark with a closed bar (call AFTER its exit check).

        Long high-water is the running max high, short is the running min low. Doing this *after*
        the bar's :meth:`resolve_exit` keeps the trailing/breakeven stop no-lookahead: a bar's own
        favourable wick can never raise the stop that the same bar's adverse wick then hits.
        """
        pos = self.position
        if pos is None or pos.high_water is None:
            return
        if pos.side == PositionSide.long:
            pos.high_water = max(pos.high_water, candle.high)
        else:
            pos.high_water = min(pos.high_water, candle.low)

    # ------------------------------------------------------------------- exit
    def resolve_exit(self, candle: Kline, bar_index: int) -> ExitResolution | None:
        pos = self.position
        if pos is None:
            return None
        # Tighten the stop from trade management (trailing / fee-adjusted breakeven). high_water
        # reflects only PRIOR bars (updated after each bar), so this is no-lookahead.
        if self.exit_policy.is_active and pos.high_water is not None:
            pos.stop = self.exit_policy.managed_stop(
                side=pos.side, entry_ref=pos.entry_ref, risk_per_unit=pos.risk_per_unit,
                original_stop=pos.stop, high_water=pos.high_water,
            )
        if pos.side == PositionSide.long:
            hit_stop = candle.low <= pos.stop
            hit_target = pos.target is not None and candle.high >= pos.target
        else:
            hit_stop = candle.high >= pos.stop
            hit_target = pos.target is not None and candle.low <= pos.target

        if hit_stop and hit_target:
            # Intrabar order unknown -> conservative: assume the stop filled first.
            return ExitResolution(pos.stop, ExitReason.stop_loss, True)
        if hit_stop:
            return ExitResolution(pos.stop, ExitReason.stop_loss, False)
        if hit_target and pos.target is not None:
            return ExitResolution(pos.target, ExitReason.take_profit, False)
        if (
            self.max_holding_bars is not None
            and (bar_index - pos.entry_index) >= self.max_holding_bars
        ):
            return ExitResolution(candle.close, ExitReason.time_exit, False)
        return None

    def close_position(self, resolution: ExitResolution, *, bar_index: int) -> ClosedEconomics:
        pos = self.position
        if pos is None:
            raise RuntimeError("no position to close")
        cost = self.cost_model
        direction = Decimal("1") if pos.side == PositionSide.long else Decimal("-1")
        exit_is_buy = pos.side == PositionSide.short  # closing a short = buy
        exit_ref = resolution.exit_ref
        exit_fill = cost.fill_price(exit_ref, is_buy=exit_is_buy)
        qty = pos.quantity

        raw_pnl = (exit_ref - pos.entry_ref) * qty * direction
        spread_cost = cost.spread_cost(pos.entry_ref, qty) + cost.spread_cost(exit_ref, qty)
        slippage_cost = cost.slippage_cost(pos.entry_ref, qty) + cost.slippage_cost(exit_ref, qty)
        fees = cost.fee(pos.entry_ref * qty) + cost.fee(exit_ref * qty)
        net_pnl = raw_pnl - spread_cost - slippage_cost - fees

        initial_risk = pos.risk_per_unit * qty
        r_multiple = net_pnl / initial_risk if initial_risk > 0 else Decimal("0")
        realized_rr = (
            ((exit_ref - pos.entry_ref) * direction) / pos.risk_per_unit
            if pos.risk_per_unit > 0
            else Decimal("0")
        )

        economics = ClosedEconomics(
            side=pos.side,
            quantity=qty,
            entry_ref=pos.entry_ref,
            entry_fill=pos.entry_fill,
            exit_ref=exit_ref,
            exit_fill=exit_fill,
            gross_pnl=raw_pnl,
            fees=fees,
            slippage_cost=slippage_cost,
            spread_cost=spread_cost,
            net_pnl=net_pnl,
            initial_risk=initial_risk,
            r_multiple=r_multiple,
            planned_rr=pos.planned_rr,
            realized_rr=realized_rr,
            bars_held=bar_index - pos.entry_index,
            exit_reason=resolution.reason,
            ambiguous=resolution.ambiguous,
        )
        self.position = None
        return economics
