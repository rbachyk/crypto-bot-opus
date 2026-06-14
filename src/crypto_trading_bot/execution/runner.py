"""Paper / shadow trading runner.

Drives a deterministic candle stream through: strategy → risk engine (final
authority) → simulated execution. No real exchange orders are ever placed, no
private API is used, and no credentials are required.

* **Paper**: simulated internal orders, fills, positions, and closed trades.
* **Shadow**: theoretical order *intents* and recorded decisions only (no fills,
  no positions) plus a theoretical closed-trade record of what would have happened.

Non-lookahead: a signal computed on bar *i*'s close is executed at bar *i+1*'s open.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.backtest.models import ExitReason
from crypto_trading_bot.domain.enums import OrderSide, PositionSide
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import (
    ClosedEconomics,
    OrderIntent,
    RunConfig,
    RunMode,
    RunResult,
    SimPosition,
)
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.strategies.base import Signal, Strategy

_ZERO = Decimal("0")


def _entry_order_side(side: PositionSide) -> str:
    return OrderSide.buy.value if side == PositionSide.long else OrderSide.sell.value


def _exit_order_side(side: PositionSide) -> str:
    return OrderSide.sell.value if side == PositionSide.long else OrderSide.buy.value


class TradingRunner:
    def __init__(
        self,
        *,
        mode: RunMode,
        strategy: Strategy,
        risk_engine: RiskEngine,
        recorder: OperationalRecorder,
        broker: SimulatedBroker,
        config: RunConfig | None = None,
        market: MarketConditions | None = None,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        if mode not in (RunMode.paper, RunMode.shadow):
            raise ValueError(f"unsupported run mode: {mode}")
        self.mode = mode
        self.strategy = strategy
        self.risk_engine = risk_engine
        self.recorder = recorder
        self.broker = broker
        self.config = config or RunConfig()
        self.market = market or MarketConditions()
        # Optional: classify+record the market regime at each decision bar. The
        # detector *only* labels/explains — it never gates orders here (the
        # deterministic risk engine remains the sole authority on entries).
        self.regime_detector = regime_detector
        self._seq = 0

    # ------------------------------------------------------------------ run
    def run(self, candles: Sequence[Kline]) -> RunResult:
        symbol = candles[0].symbol if candles else ""
        timeframe = str(candles[0].timeframe) if candles else ""
        result = RunResult(
            mode=self.mode.value,
            symbol=symbol,
            timeframe=timeframe,
            candle_count=len(candles),
            starting_equity=self.config.starting_equity,
            ending_equity=self.config.starting_equity,
        )
        self._equity = self.config.starting_equity
        self._peak_equity = self.config.starting_equity
        self._realized = _ZERO
        self._consecutive_losses = 0
        self._emitted_emergency = False
        self._emitted_paused = False
        self._entry_regime: str | None = None
        pending: Signal | None = None
        pending_regime: str | None = None

        self.recorder.record_audit(
            event_type="run_start",
            message=f"{self.mode.value} run start",
            context={"mode": self.mode.value, "symbol": symbol, "timeframe": timeframe},
        )

        for i, candle in enumerate(candles):
            # 1) Execute a pending entry at this bar's open (next-bar fill).
            if pending is not None and not self.broker.has_position():
                self._entry_regime = pending_regime
                self._try_enter(pending, candle, i, result, regime=pending_regime)
                pending = None
                pending_regime = None

            # 2) Manage an open simulated position.
            if self.broker.has_position():
                resolution = self.broker.resolve_exit(candle, i)
                if resolution is not None:
                    self._close(candle, i, resolution, result)
                continue

            # 3) Flat: evaluate the strategy for a possible next-bar entry.
            if pending is None and (i + 1) >= self.strategy.warmup:
                signal = self.strategy.evaluate(candles[: i + 1])
                # Classify the regime at the decision bar (no lookahead).
                regime = self._classify(candles[: i + 1])
                if signal.is_entry:
                    pending = signal
                    pending_regime = regime
                elif self.config.record_no_trade:
                    self._record_no_trade(candle, result, regime=regime)

        # Close any open position at end-of-data, conservatively (it had no
        # stop/target/time exit on the final bar, else step 2 would have closed it).
        if self.broker.has_position():
            last = candles[-1]
            self._close(last, len(candles) - 1, _EndOfData(last.close), result)

        result.ending_equity = self._equity
        result.net_pnl = self._realized
        self.recorder.record_account_snapshot(
            equity=self._equity, balance=self._equity, open_positions=0
        )
        self.recorder.record_audit(
            event_type="run_stop",
            message=f"{self.mode.value} run stop",
            context={
                "mode": self.mode.value,
                "accepted": result.accepted,
                "rejected": result.rejected,
                "no_trade": result.no_trade,
                "trades_closed": result.trades_closed,
            },
        )
        return result

    # -------------------------------------------------------------- helpers
    def _next_coid(self, kind: str, candle: Kline) -> str:
        self._seq += 1
        open_ms = int(candle.open_time.timestamp() * 1000)
        return self.recorder.build_client_order_id(f"{kind}-{open_ms}-{self._seq}")

    def _account_state(self) -> AccountState:
        return AccountState(
            equity=self._equity,
            available_balance=self._equity,
            realized_pnl_today=self._realized,
            realized_pnl_week=self._realized,
            day_start_equity=self.config.starting_equity,
            week_start_equity=self.config.starting_equity,
            peak_equity=self._peak_equity,
            consecutive_losses=self._consecutive_losses,
            open_positions=1 if self.broker.has_position() else 0,
        )

    def _classify(self, history: Sequence[Kline]) -> str | None:
        if self.regime_detector is None:
            return None
        return self.regime_detector.classify(history).regime.value

    def _record_no_trade(
        self, candle: Kline, result: RunResult, *, regime: str | None = None
    ) -> None:
        result.no_trade += 1
        self.recorder.record_strategy_decision(
            symbol=candle.symbol,
            strategy_name=self.strategy.name,
            action="no_trade",
            rationale="strategy flat",
            regime=regime,
        )

    def _try_enter(
        self,
        signal: Signal,
        candle: Kline,
        index: int,
        result: RunResult,
        *,
        regime: str | None = None,
    ) -> None:
        result.entry_signals += 1
        side = PositionSide(signal.type.value)
        entry_ref = candle.open
        assert signal.stop_loss is not None

        strat_decision = self.recorder.record_strategy_decision(
            symbol=candle.symbol,
            strategy_name=self.strategy.name,
            action="enter",
            side=side.value,
            proposed_entry=entry_ref,
            proposed_stop=signal.stop_loss,
            proposed_target=signal.take_profit,
            rationale=signal.rationale,
            regime=regime,
        )

        proposal = TradeProposal(
            symbol=candle.symbol,
            side=side,
            entry_price=entry_ref,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            strategy_name=self.strategy.name,
            timeframe=str(candle.timeframe),
        )
        decision = self.risk_engine.evaluate(proposal, self._account_state(), market=self.market)

        self.recorder.record_risk_decision(
            symbol=candle.symbol,
            approved=decision.approved,
            reject_reason=decision.reason.value if decision.reason else None,
            requested_risk=self.risk_engine.config.risk_per_trade_pct,
            approved_quantity=decision.approved_quantity,
            stop_price=signal.stop_loss,
            account_equity=self._equity,
            strategy_decision_id=strat_decision.id,
        )

        if not decision.approved:
            result.rejected += 1
            reason = decision.reason.value if decision.reason else "unknown_state"
            result.rejections_by_reason[reason] = result.rejections_by_reason.get(reason, 0) + 1
            self._maybe_audit_block(reason, candle, result)
            return

        # Approved: build the (would-be) order intent.
        assert decision.approved_quantity is not None
        intent = OrderIntent(
            client_order_id=self._next_coid("entry", candle),
            symbol=candle.symbol,
            side=side,
            order_type="market",
            quantity=decision.approved_quantity,
            reference_price=entry_ref,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            strategy_name=self.strategy.name,
            rationale=signal.rationale,
        )
        result.accepted += 1
        position = self.broker.open_position(intent, bar_index=index, when=candle.open_time)

        if self.mode == RunMode.paper:
            self._record_paper_entry(intent, position, candle)
        else:
            self._record_shadow_intent(intent, candle)

    def _record_paper_entry(
        self, intent: OrderIntent, position: SimPosition, candle: Kline
    ) -> None:
        order = self.recorder.record_order(
            client_order_id=intent.client_order_id,
            symbol=intent.symbol,
            side=_entry_order_side(intent.side),
            order_type="market",
            status="filled",
            quantity=intent.quantity,
            price=position.entry_fill,
            stop_price=intent.stop_loss,
            filled_quantity=intent.quantity,
            strategy_name=intent.strategy_name,
            when=candle.open_time,
        )
        self.recorder.record_fill(
            order_id=order.id,
            symbol=intent.symbol,
            side=_entry_order_side(intent.side),
            price=position.entry_fill,
            quantity=intent.quantity,
            fee=self.broker.cost_model.fee(position.entry_fill * intent.quantity),
            when=candle.open_time,
        )
        db_position = self.recorder.open_position(
            symbol=intent.symbol,
            side=intent.side.value,
            quantity=intent.quantity,
            entry_price=position.entry_fill,
            when=candle.open_time,
        )
        position.order_id = order.id
        position.position_id = db_position.id

    def _record_shadow_intent(self, intent: OrderIntent, candle: Kline) -> None:
        # A *theoretical* order intent — recorded, never sent. No fill/position.
        self.recorder.record_order(
            client_order_id=intent.client_order_id,
            symbol=intent.symbol,
            side=_entry_order_side(intent.side),
            order_type="market",
            status="intent",
            quantity=intent.quantity,
            price=intent.reference_price,
            stop_price=intent.stop_loss,
            strategy_name=intent.strategy_name,
            when=candle.open_time,
        )

    def _close(self, candle: Kline, index: int, resolution: object, result: RunResult) -> None:
        position = self.broker.position
        assert position is not None
        economics = self.broker.close_position(resolution, bar_index=index)  # type: ignore[arg-type]
        result.trades_closed += 1
        self._equity += economics.net_pnl
        self._realized += economics.net_pnl
        self._peak_equity = max(self._peak_equity, self._equity)
        self._consecutive_losses = self._consecutive_losses + 1 if economics.net_pnl < 0 else 0

        if self.mode == RunMode.paper:
            self._record_paper_exit(position, economics, candle)
        # Record the (theoretical for shadow / realized for paper) closed trade.
        self._record_closed_trade(position, economics, candle)

    def _record_paper_exit(
        self, position: SimPosition, economics: ClosedEconomics, candle: Kline
    ) -> None:
        exit_coid = self._next_coid("exit", candle)
        exit_order = self.recorder.record_order(
            client_order_id=exit_coid,
            symbol=candle.symbol,
            side=_exit_order_side(position.side),
            order_type="market",
            status="filled",
            quantity=economics.quantity,
            price=economics.exit_fill,
            filled_quantity=economics.quantity,
            strategy_name=position.strategy_name,
            when=candle.close_time,
        )
        self.recorder.record_fill(
            order_id=exit_order.id,
            symbol=candle.symbol,
            side=_exit_order_side(position.side),
            price=economics.exit_fill,
            quantity=economics.quantity,
            fee=self.broker.cost_model.fee(economics.exit_fill * economics.quantity),
            when=candle.close_time,
        )
        if position.position_id is not None:
            db_position = self.recorder.positions.get(position.position_id)
            if db_position is not None:
                self.recorder.close_position(
                    db_position, realized_pnl=economics.net_pnl, when=candle.close_time
                )

    def _record_closed_trade(
        self, position: SimPosition, economics: ClosedEconomics, candle: Kline
    ) -> None:
        self.recorder.record_closed_trade(
            symbol=candle.symbol,
            side=position.side.value,
            strategy_name=position.strategy_name,
            quantity=economics.quantity,
            entry_price=economics.entry_fill,
            exit_price=economics.exit_fill,
            gross_pnl=economics.gross_pnl,
            fees=economics.fees,
            funding=_ZERO,
            net_pnl=economics.net_pnl,
            initial_risk=economics.initial_risk,
            r_multiple=economics.r_multiple,
            planned_rr=economics.planned_rr,
            realized_rr=economics.realized_rr,
            opened_at=position.entry_time,
            closed_at=candle.close_time,
            regime=self._entry_regime,
        )

    def _maybe_audit_block(self, reason: str, candle: Kline, result: RunResult) -> None:
        if reason == "emergency_stop_active":
            result.emergency_blocks += 1
            if not self._emitted_emergency:
                self._emitted_emergency = True
                self.recorder.record_audit(
                    event_type="emergency_stop_block",
                    message="emergency stop blocked a new entry",
                    severity="critical",
                    context={"symbol": candle.symbol},
                )
        elif reason == "new_entries_paused":
            result.paused_blocks += 1
            if not self._emitted_paused:
                self._emitted_paused = True
                self.recorder.record_audit(
                    event_type="entries_paused_block",
                    message="new entries paused blocked a new entry",
                    context={"symbol": candle.symbol},
                )
        elif reason == "stale_data":
            result.stale_blocks += 1


class _EndOfData:
    """Synthetic exit resolution for a position still open at end-of-data."""

    def __init__(self, exit_ref: Decimal) -> None:
        self.exit_ref = exit_ref
        self.reason = ExitReason.end_of_data
        self.ambiguous = False
