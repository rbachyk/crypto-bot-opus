"""Directional **demo** execution runner — strategy → risk → real Bybit-demo orders.

.. deprecated::
    Superseded by the **canonical** demo path
    :class:`~crypto_trading_bot.execution.canonical_demo_runner.CanonicalDemoRunner`
    (candidate → :class:`PortfolioRiskManager` → demo adapter), reached via the dashboard
    ``/demo-session`` endpoint. This single-symbol ``strategy.evaluate`` → ``RiskEngine`` runner is
    kept only for the standalone ``scripts/run_demo.py`` loop; both now honour the
    ``ENABLE_DEMO_TRADING`` master switch (placement degrades to dry-run when it is off). Prefer the
    canonical path for new work.

The live counterpart of the paper :class:`~crypto_trading_bot.execution.runner.TradingRunner`: each
``step`` evaluates the strategy on the latest history, lets the **deterministic risk engine** size
or reject the entry, and (if approved) places a **real demo order** via
:class:`~crypto_trading_bot.exchange.bybit.demo.BybitDemoExecutionClient` with the stop/target
attached, recording the decision/risk/order under the run's ``session_id``. ``reconcile`` checks
our view against the exchange's actual position.

Demo only — the client refuses a mainnet environment, and the risk engine remains the sole entry
authority. The exchange manages the stop/target once the entry fills (v1 holds while a position is
open). Both the client and a clock are injectable, so the whole flow is testable without network.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.strategies.base import Strategy

_log = get_logger("execution.demo_runner")
_ZERO = Decimal("0")


@dataclass(frozen=True)
class DemoStepResult:
    action: str  # enter | hold | reject | no_trade | blocked
    reason: str
    client_order_id: str | None = None
    approved_quantity: Decimal | None = None
    side: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "client_order_id": self.client_order_id,
            "approved_quantity": str(self.approved_quantity)
            if self.approved_quantity is not None
            else None,
            "side": self.side,
        }


@dataclass(frozen=True)
class DemoReconcileReport:
    symbol: str
    exchange_open: bool
    exchange_size: Decimal
    exchange_side: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "exchange_open": self.exchange_open,
            "exchange_size": str(self.exchange_size),
            "exchange_side": self.exchange_side,
            "detail": self.detail,
        }


def _parse_equity(wallet: dict[str, Any], fallback: Decimal) -> Decimal:
    """Best-effort total equity from a Bybit wallet response; fall back if absent/garbled."""
    try:
        rows = wallet.get("list") or []
        if rows and rows[0].get("totalEquity") not in (None, ""):
            return Decimal(str(rows[0]["totalEquity"]))
    except (ValueError, TypeError, KeyError, IndexError):
        pass
    return fallback


class DemoTradingRunner:
    """One symbol's strategy → risk → demo-order cycle, recorded under a session."""

    def __init__(
        self,
        *,
        client: BybitDemoExecutionClient,
        risk_engine: RiskEngine,
        recorder: OperationalRecorder,
        strategy: Strategy,
        symbol: str,
        starting_equity: Decimal = Decimal("100"),
        market: MarketConditions | None = None,
        place: bool = True,
    ) -> None:
        self.client = client
        self.risk_engine = risk_engine
        self.recorder = recorder
        self.strategy = strategy
        self.symbol = symbol
        self.starting_equity = starting_equity
        self.market = market
        # When False (dry-run), an approved entry is recorded but no real demo order is placed.
        self.place = place

    # ----------------------------------------------------------- account view
    def _account_state(self) -> AccountState:
        equity = _parse_equity(self.client.get_wallet_balance(), self.starting_equity)
        open_syms = frozenset(p.symbol for p in self.client.get_positions() if p.is_open)
        return AccountState(
            equity=equity,
            available_balance=equity,
            day_start_equity=self.starting_equity,
            week_start_equity=self.starting_equity,
            peak_equity=max(equity, self.starting_equity),
            open_positions=len(open_syms),
            open_position_symbols=open_syms,
        )

    # ------------------------------------------------------------------ step
    def step(
        self,
        history: Sequence[Kline],
        *,
        market: MarketConditions | None = None,
        emergency_stop: bool = False,
    ) -> DemoStepResult:
        """One cycle: reconcile, then (if flat + approved) place a real demo entry."""
        mkt = market or self.market or MarketConditions(emergency_stop_active=emergency_stop)

        # Already holding on the exchange → let the attached stop/target run; just hold.
        if any(p.is_open for p in self.client.get_positions(symbol=self.symbol)):
            return DemoStepResult("hold", "position_open_on_exchange")
        if emergency_stop or mkt.emergency_stop_active:
            return DemoStepResult("blocked", "emergency_stop")
        if not history:
            return DemoStepResult("no_trade", "no_history")

        signal = self.strategy.evaluate(history)
        if not signal.is_entry or signal.stop_loss is None:
            self.recorder.record_strategy_decision(
                symbol=self.symbol, strategy_name=self.strategy.name,
                action="no_trade", rationale=signal.rationale,
            )
            return DemoStepResult("no_trade", "no_entry_signal")

        entry_ref = history[-1].close
        side = PositionSide(signal.type.value)
        strat_dec = self.recorder.record_strategy_decision(
            symbol=self.symbol, strategy_name=self.strategy.name, action="enter", side=side.value,
            proposed_entry=entry_ref, proposed_stop=signal.stop_loss,
            proposed_target=signal.take_profit, rationale=signal.rationale,
        )
        proposal = TradeProposal(
            symbol=self.symbol, side=side, entry_price=entry_ref, stop_loss=signal.stop_loss,
            take_profit=signal.take_profit, strategy_name=self.strategy.name,
            timeframe=str(history[-1].timeframe),
        )
        account = self._account_state()
        decision = self.risk_engine.evaluate(proposal, account, market=mkt)
        self.recorder.record_risk_decision(
            symbol=self.symbol, approved=decision.approved,
            reject_reason=decision.reason.value if decision.reason else None,
            requested_risk=self.risk_engine.config.risk_per_trade_pct,
            approved_quantity=decision.approved_quantity, stop_price=signal.stop_loss,
            account_equity=account.equity, strategy_decision_id=strat_dec.id,
        )
        if not decision.approved or decision.approved_quantity is None:
            reason = decision.reason.value if decision.reason else "unknown_state"
            _log.info("demo_entry_rejected", symbol=self.symbol, reason=reason)
            return DemoStepResult("reject", reason, side=side.value)

        # Approved → place the real demo order (market entry with stop/target attached), unless
        # this is a dry-run (record the would-be order but don't touch the exchange).
        coid = self.recorder.build_client_order_id(f"demo-{uuid.uuid4().hex[:12]}")
        if self.place:
            order = self.client.place_order(
                symbol=self.symbol, side=side, qty=decision.approved_quantity,
                client_order_id=coid, order_type="Market",
                stop_loss=signal.stop_loss, take_profit=signal.take_profit,
            )
            status = str(order.status)
        else:
            status = "dry_run"
        self.recorder.record_order(
            client_order_id=coid, symbol=self.symbol, side=side.value, order_type="Market",
            status=status, quantity=decision.approved_quantity, strategy_name=self.strategy.name,
        )
        _log.info(
            "demo_entry_placed" if self.place else "demo_entry_dry_run", symbol=self.symbol,
            side=side.value, qty=str(decision.approved_quantity), client_order_id=coid,
        )
        return DemoStepResult(
            "enter" if self.place else "enter_dry", "order_placed" if self.place else "dry_run",
            client_order_id=coid, approved_quantity=decision.approved_quantity, side=side.value,
        )

    # ------------------------------------------------------------- reconcile
    def reconcile(self) -> DemoReconcileReport:
        """Compare our view with the exchange's actual position for this symbol."""
        positions = [p for p in self.client.get_positions(symbol=self.symbol) if p.is_open]
        if not positions:
            return DemoReconcileReport(self.symbol, False, _ZERO, "", "flat on exchange")
        pos = positions[0]
        return DemoReconcileReport(
            self.symbol, True, pos.size, pos.side,
            f"open {pos.side} {pos.size} @ {pos.entry_price}",
        )


@dataclass
class DemoRunSummary:
    symbol: str
    steps: int = 0
    entries: int = 0
    rejects: int = 0
    holds: int = 0
    no_trades: int = 0
    blocked: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)

    def record(self, r: DemoStepResult) -> None:
        self.steps += 1
        bucket = {
            "enter": "entries", "enter_dry": "entries", "reject": "rejects", "hold": "holds",
            "no_trade": "no_trades", "blocked": "blocked",
        }.get(r.action)
        if bucket:
            setattr(self, bucket, getattr(self, bucket) + 1)
        if r.action == "reject":
            self.rejections_by_reason[r.reason] = self.rejections_by_reason.get(r.reason, 0) + 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "steps": self.steps, "entries": self.entries,
            "rejects": self.rejects, "holds": self.holds, "no_trades": self.no_trades,
            "blocked": self.blocked, "rejections_by_reason": dict(self.rejections_by_reason),
        }
