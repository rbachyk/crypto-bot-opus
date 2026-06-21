"""Demo trading **session** — opens a run, wires the demo runner, records under one session_id.

A context manager that owns a Bybit-**demo** run end to end: it opens a
:class:`~crypto_trading_bot.db.models.TradingSession` (mode ``bybit_demo``), builds the demo REST
client + :class:`~crypto_trading_bot.execution.recorder.OperationalRecorder` +
:class:`~crypto_trading_bot.execution.demo_runner.DemoTradingRunner`, and closes the session on
exit with its final equity. Each :meth:`step` is one strategy → risk → demo-order cycle; the outer
loop (e.g. ``scripts/run_demo.py``) calls it once per newly-closed candle.

Demo only. The runner defaults to ``place=False`` here so nothing trades until you opt in.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from types import TracebackType

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.repositories import TradingSessionRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.execution.demo_runner import (
    DemoReconcileReport,
    DemoRunSummary,
    DemoStepResult,
    DemoTradingRunner,
    _parse_equity,
)
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import Strategy

_log = get_logger("execution.demo_session")


class DemoTradingSession:
    """Owns a demo run: opens/closes the session and exposes ``step``/``reconcile``."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        symbol: str,
        strategy: Strategy,
        client: BybitDemoExecutionClient | None = None,
        place: bool = False,
    ) -> None:
        self.database = database
        self.settings = settings
        self.symbol = symbol
        self.strategy = strategy
        self.place_requested = place
        # Master demo switch (P2P): even with --place, never send orders unless demo is explicitly
        # enabled. Disabled by default -> a requested placement degrades to dry-run, fail-safe.
        self.place = place and settings.enable_demo_trading
        if place and not settings.enable_demo_trading:
            _log.warning(
                "demo_place_downgraded_to_dry_run",
                reason="enable_demo_trading_is_false", symbol=symbol,
            )
        self.instance = settings.bot_instance_id
        self.session_id = new_id()
        self.starting_equity = Decimal(str(settings.account_starting_capital_usd))
        self._client = client  # injectable for tests; built from settings otherwise
        self.summary = DemoRunSummary(symbol=symbol)
        self.runner: DemoTradingRunner | None = None

    def __enter__(self) -> DemoTradingSession:
        self.client = self._client or BybitDemoExecutionClient.from_settings(self.settings)
        with self.database.session() as session:
            TradingSessionRepository(session).create(
                bot_instance_id=self.instance,
                session_id=self.session_id,
                trading_mode="bybit_demo",
                status="active",
                strategy_name=self.strategy.name,
                strategy_version=getattr(self.strategy, "version", None),
                config_version=self.strategy.config_hash()
                if hasattr(self.strategy, "config_hash")
                else None,
                symbols=[self.symbol],
                starting_equity=self.starting_equity,
                started_at=utcnow(),
            )
            session.flush()
        _log.info(
            "demo_session_open", session_id=self.session_id, symbol=self.symbol, place=self.place
        )
        return self

    def step(self, history: Sequence[Kline], *, emergency_stop: bool = False) -> DemoStepResult:
        # A fresh DB session per step keeps the recorder writes isolated and committed.
        with self.database.session() as session:
            recorder = OperationalRecorder(
                session,
                bot_instance_id=self.instance,
                order_client_id_prefix=self.settings.order_client_id_prefix,
                trading_mode="bybit_demo",
                session_id=self.session_id,
            )
            runner = DemoTradingRunner(
                client=self.client, risk_engine=RiskEngine.from_settings(self.settings),
                recorder=recorder, strategy=self.strategy, symbol=self.symbol,
                starting_equity=self.starting_equity, place=self.place,
            )
            result = runner.step(history, emergency_stop=emergency_stop)
            self.summary.record(result)
            return result

    def reconcile(self) -> DemoReconcileReport:
        with self.database.session() as session:
            recorder = OperationalRecorder(
                session, bot_instance_id=self.instance,
                order_client_id_prefix=self.settings.order_client_id_prefix,
                trading_mode="bybit_demo", session_id=self.session_id,
            )
            runner = DemoTradingRunner(
                client=self.client, risk_engine=RiskEngine.from_settings(self.settings),
                recorder=recorder, strategy=self.strategy, symbol=self.symbol,
                starting_equity=self.starting_equity, place=self.place,
            )
            return runner.reconcile()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            ending = _parse_equity(self.client.get_wallet_balance(), self.starting_equity)
        except Exception:
            ending = self.starting_equity
        with self.database.session() as session:
            TradingSessionRepository(session).close(
                self.session_id, bot_instance_id=self.instance, ending_equity=ending
            )
        if self._client is None:  # we built the client → we close it
            self.client.close()
        _log.info("demo_session_close", session_id=self.session_id, summary=self.summary.to_dict())
