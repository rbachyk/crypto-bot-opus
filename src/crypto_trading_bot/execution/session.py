"""Wire-up helper to run a paper/shadow session over a candle sequence."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.config.settings import Settings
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
    database = Database.from_settings(settings)
    try:
        with database.session() as session:
            recorder = OperationalRecorder(
                session,
                bot_instance_id=settings.bot_instance_id,
                order_client_id_prefix=settings.order_client_id_prefix,
                trading_mode=mode.value,
            )
            runner = TradingRunner(
                mode=mode,
                strategy=strategy or MovingAverageTrendPullback(),
                risk_engine=RiskEngine.from_settings(settings),
                recorder=recorder,
                broker=SimulatedBroker(cost_model, max_holding_bars=max_holding_bars),
                config=RunConfig(
                    starting_equity=Decimal(str(settings.account_starting_capital_usd)),
                    max_holding_bars=max_holding_bars,
                ),
                market=market,
            )
            return runner.run(candles)
    finally:
        database.dispose()
