"""Real-time demo account recorder — persist private-WS fills/positions under a run.

The account-side complement to the public collector: it consumes the **private** WebSocket
(:class:`~crypto_trading_bot.exchange.bybit.private_websocket.BybitPrivateWebSocket`) and persists
the demo account's own executions (fills) and position snapshots to the DB, tagged with the run's
``session_id``. So while :class:`~crypto_trading_bot.execution.demo_runner.DemoTradingRunner`
*places* orders, this records what the exchange *actually did*, in real time — the feedback half of
the loop. Fills are deduplicated by ``execId`` across reconnects.

Demo/private data only. The WS transport is injectable, so this is fully testable without a socket.

Status: demo-reconciliation infrastructure, validated by tests but **not yet wired** into the
canonical demo path (``CanonicalDemoRunner`` does not yet consume an account stream). Kept for the
demo fill/position reconciliation a real demo run will need (Gate D); intentionally not deleted.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.exchange.bybit.mapper import ExchangeFill, ExchangePosition
from crypto_trading_bot.exchange.bybit.private_websocket import BybitPrivateWebSocket
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.logging_config import get_logger

_log = get_logger("execution.demo_account_stream")
_ZERO = Decimal("0")


class DemoAccountStream:
    """Persist the demo account's real-time fills + position snapshots (session-tagged)."""

    def __init__(
        self,
        websocket: BybitPrivateWebSocket,
        *,
        database: Database,
        settings: Settings,
        session_id: str,
    ) -> None:
        self.ws = websocket
        self.database = database
        self.settings = settings
        self.session_id = session_id
        self.instance = settings.bot_instance_id
        self._seen_exec_ids: set[str] = set()
        self.fills = 0
        self.position_updates = 0

    def _recorder(self, session: object) -> OperationalRecorder:
        return OperationalRecorder(
            session,  # type: ignore[arg-type]
            bot_instance_id=self.instance,
            order_client_id_prefix=self.settings.order_client_id_prefix,
            trading_mode="bybit_demo",
            session_id=self.session_id,
        )

    def on_execution(self, fill: ExchangeFill) -> None:
        if fill.exec_id and fill.exec_id in self._seen_exec_ids:
            return  # already recorded (a reconnect replayed it)
        if fill.exec_id:
            self._seen_exec_ids.add(fill.exec_id)
        with self.database.session() as session:
            self._recorder(session).record_fill(
                symbol=fill.symbol, side=fill.side, price=fill.price or _ZERO,
                quantity=fill.quantity or _ZERO, fee=fill.fee or _ZERO,
            )
        self.fills += 1
        _log.info("demo_fill_recorded", symbol=fill.symbol, exec_id=fill.exec_id)

    def on_position(self, position: ExchangePosition) -> None:
        # Record a lightweight account snapshot per position update (equity tracked elsewhere).
        with self.database.session() as session:
            self._recorder(session).record_account_snapshot(
                equity=_ZERO, balance=_ZERO, open_positions=1 if position.is_open else 0
            )
        self.position_updates += 1

    def run(self, *, stop: Callable[[], bool] | None = None) -> None:
        """Stream + persist private account updates until ``stop()`` (None = forever)."""
        _log.info("demo_account_stream_start", session_id=self.session_id, url=self.ws.url)
        self.ws.run(on_execution=self.on_execution, on_position=self.on_position, stop=stop)
