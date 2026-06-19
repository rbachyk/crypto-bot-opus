"""Wire-up helper to run a paper/shadow session over a candle sequence."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.db.base import new_id, utcnow
from crypto_trading_bot.db.repositories import TradingSessionRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import RunConfig, RunMode, RunResult
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.execution.runner import TradingRunner
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import MarketConditions
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback


def run_trading_session(
    *,
    mode: RunMode,
    candles: Sequence[Kline],
    settings: Settings,
    strategy: Strategy | None = None,
    cost_model: ConservativeCostModel | None = None,
    market: MarketConditions | None = None,
    max_holding_bars: int | None = None,
) -> RunResult:
    """Build the strategy → risk → simulated-execution stack and run it.

    Persists all operational records via ``DATABASE_URL`` under
    ``bot_instance_id``/``ORDER_CLIENT_ID_PREFIX`` from settings. No exchange,
    no private API, no real orders.
    """
    strat = strategy or MovingAverageTrendPullback()
    starting_equity = Decimal(str(settings.account_starting_capital_usd))
    symbols = sorted({c.symbol for c in candles}) or None
    session_id = new_id()

    database = Database.from_settings(settings)
    try:
        with database.session() as session:
            # Open the run: every record below is tagged with this session_id, isolating it.
            sessions = TradingSessionRepository(session)
            sessions.create(
                bot_instance_id=settings.bot_instance_id,
                session_id=session_id,
                trading_mode=mode.value,
                status="active",
                strategy_name=strat.name,
                strategy_version=getattr(strat, "version", None),
                config_version=strat.config_hash() if hasattr(strat, "config_hash") else None,
                symbols=symbols,
                timeframe=candles[0].timeframe.value if candles else None,
                starting_equity=starting_equity,
                started_at=utcnow(),
            )
            session.flush()

            recorder = OperationalRecorder(
                session,
                bot_instance_id=settings.bot_instance_id,
                order_client_id_prefix=settings.order_client_id_prefix,
                trading_mode=mode.value,
                session_id=session_id,
            )
            runner = TradingRunner(
                mode=mode,
                strategy=strat,
                risk_engine=RiskEngine.from_settings(settings),
                recorder=recorder,
                broker=SimulatedBroker(cost_model, max_holding_bars=max_holding_bars),
                config=RunConfig(
                    starting_equity=starting_equity,
                    max_holding_bars=max_holding_bars,
                ),
                market=market,
            )
            result = runner.run(candles)
            # Close the run with its final equity.
            sessions.close(
                session_id,
                bot_instance_id=settings.bot_instance_id,
                ending_equity=result.ending_equity,
            )
            return result
    finally:
        database.dispose()
