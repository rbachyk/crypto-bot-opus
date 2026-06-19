"""Operational recorder for paper/shadow runs.

Persists every operational record (strategy decisions, risk decisions, orders,
fills, positions, closed trades, account snapshots, audit events) through the
existing repositories. Two invariants are enforced on every write:

* every record carries this instance's ``bot_instance_id`` (default ``opus``);
* every client-order-ID uses this instance's ``ORDER_CLIENT_ID_PREFIX``
  (``CBOT_OPUS``) and foreign prefixes (``CBOT_CODEX``/``CBOT_CLAUDE``) are refused.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import (
    AccountSnapshot,
    ClosedTrade,
    Fill,
    Order,
    Position,
    RiskDecision,
    StrategyDecision,
)
from crypto_trading_bot.db.repositories import (
    AccountSnapshotRepository,
    AuditEventRepository,
    ClosedTradeRepository,
    FillRepository,
    OrderRepository,
    PositionRepository,
    RiskDecisionRepository,
    StrategyDecisionRepository,
)
from crypto_trading_bot.safety.ownership import (
    assert_owned_client_order_id,
    build_client_order_id,
    owns_client_order_id,
)


class OperationalRecorder:
    def __init__(
        self,
        session: Session,
        *,
        bot_instance_id: str = "opus",
        order_client_id_prefix: str = "CBOT_OPUS",
        trading_mode: str = "paper",
        session_id: str | None = None,
    ) -> None:
        if not bot_instance_id.strip():
            raise ValueError("bot_instance_id is required")
        if not order_client_id_prefix.strip():
            raise ValueError("order_client_id_prefix is required")
        self.session = session
        self.bot_instance_id = bot_instance_id
        self.prefix = order_client_id_prefix
        self.trading_mode = trading_mode
        # Tags every persisted operational record so a run's data stays isolated.
        self.session_id = session_id
        self.orders = OrderRepository(session)
        self.fills = FillRepository(session)
        self.positions = PositionRepository(session)
        self.closed_trades = ClosedTradeRepository(session)
        self.strategy_decisions = StrategyDecisionRepository(session)
        self.risk_decisions = RiskDecisionRepository(session)
        self.account_snapshots = AccountSnapshotRepository(session)
        self.audit = AuditEventRepository(session)

    # ------------------------------------------------------- ownership / ids
    def build_client_order_id(self, suffix: str) -> str:
        """Deterministic, owned client-order-ID (``CBOT_OPUS-<suffix>``)."""
        return build_client_order_id(self.prefix, suffix)

    def manages(self, client_order_id: str) -> bool:
        return owns_client_order_id(client_order_id, self.prefix)

    def assert_managed(self, client_order_id: str) -> None:
        assert_owned_client_order_id(client_order_id, self.prefix)

    # ----------------------------------------------------------- decisions
    def record_strategy_decision(
        self,
        *,
        symbol: str,
        strategy_name: str,
        action: str,
        side: str | None = None,
        proposed_entry: Decimal | None = None,
        proposed_stop: Decimal | None = None,
        proposed_target: Decimal | None = None,
        rationale: str | None = None,
        regime: str | None = None,
    ) -> StrategyDecision:
        return self.strategy_decisions.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            symbol=symbol,
            strategy_name=strategy_name,
            action=action,
            side=side,
            proposed_entry=proposed_entry,
            proposed_stop=proposed_stop,
            proposed_target=proposed_target,
            rationale=rationale,
            regime=regime,
        )

    def record_risk_decision(
        self,
        *,
        symbol: str,
        approved: bool,
        reject_reason: str | None,
        requested_risk: Decimal | None,
        approved_quantity: Decimal | None,
        stop_price: Decimal | None,
        account_equity: Decimal | None,
        strategy_decision_id: str | None = None,
    ) -> RiskDecision:
        return self.risk_decisions.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            symbol=symbol,
            approved=approved,
            reject_reason=reject_reason,
            requested_risk=requested_risk,
            approved_quantity=approved_quantity,
            stop_price=stop_price,
            account_equity=account_equity,
            strategy_decision_id=strategy_decision_id,
        )

    # -------------------------------------------------------------- orders
    def record_order(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: str,
        order_type: str,
        status: str,
        quantity: Decimal,
        price: Decimal | None = None,
        stop_price: Decimal | None = None,
        filled_quantity: Decimal = Decimal("0"),
        strategy_name: str | None = None,
        when: datetime | None = None,
    ) -> Order:
        # Hard guard: never manage a foreign-prefixed order.
        self.assert_managed(client_order_id)
        return self.orders.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            client_order_id=client_order_id,
            symbol=symbol,
            side=side,
            order_type=order_type,
            status=status,
            quantity=quantity,
            price=price,
            stop_price=stop_price,
            filled_quantity=filled_quantity,
            strategy_name=strategy_name,
            updated_at=when,
        )

    def record_fill(
        self,
        *,
        order_id: str | None = None,
        symbol: str,
        side: str,
        price: Decimal,
        quantity: Decimal,
        fee: Decimal,
        when: datetime | None = None,
    ) -> Fill:
        return self.fills.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            order_id=order_id,
            symbol=symbol,
            side=side,
            price=price,
            quantity=quantity,
            fee=fee,
            fee_currency="USDT",
            filled_at=when,
        )

    # ----------------------------------------------------------- positions
    def open_position(
        self,
        *,
        symbol: str,
        side: str,
        quantity: Decimal,
        entry_price: Decimal,
        when: datetime | None = None,
    ) -> Position:
        return self.positions.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            is_open=True,
            opened_at=when,
            updated_at=when,
        )

    def close_position(
        self, position: Position, *, realized_pnl: Decimal, when: datetime | None = None
    ) -> Position:
        return self.positions.update(
            position, is_open=False, realized_pnl=realized_pnl, updated_at=when
        )

    def record_closed_trade(self, **kwargs: Any) -> ClosedTrade:
        return self.closed_trades.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            **kwargs,
        )

    def record_account_snapshot(
        self, *, equity: Decimal, balance: Decimal, open_positions: int
    ) -> AccountSnapshot:
        return self.account_snapshots.create(
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
            equity=equity,
            balance=balance,
            open_positions=open_positions,
        )

    # -------------------------------------------------------------- audit
    def record_audit(
        self,
        *,
        event_type: str,
        message: str,
        severity: str = "info",
        context: dict[str, Any] | None = None,
    ) -> None:
        self.audit.record(
            bot_instance_id=self.bot_instance_id,
            event_type=event_type,
            message=message,
            severity=severity,
            trading_mode=self.trading_mode,
            context=context,
        )
