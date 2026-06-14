"""Shared helpers for paper/shadow execution tests."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import RunConfig, RunMode
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.execution.runner import TradingRunner
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import MarketConditions
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
from tests.conftest import make_kline

MIN = 60_000
D = Decimal


def candle(i: int, o: str, h: str, low: str, c: str) -> Kline:
    return make_kline(open_ms=i * MIN, open=o, high=h, low=low, close=c)


class OneShotStrategy(Strategy):
    """Fires a fixed signal exactly when history reaches ``fire_len`` candles."""

    name = "oneshot"

    def __init__(self, fire_len: int, signal: Signal) -> None:
        self.fire_len = fire_len
        self.signal = signal

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return self.signal if len(history) == self.fire_len else FLAT


def long_signal(stop: str = "95", target: str = "110") -> Signal:
    return Signal(SignalType.long, Decimal(stop), Decimal(target), "test long")


def winning_long_candles() -> list[Kline]:
    # Signal fires on bar 0; entry at bar 1 open=100; bar 1 hits target (no stop).
    return [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "111", "100", "110"),  # high>=110 target, low>95
    ]


def losing_long_candles() -> list[Kline]:
    return [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "100", "94", "96"),  # low<=95 stop
    ]


def make_runner(
    session: Session,
    mode: RunMode,
    *,
    strategy: Strategy,
    market: MarketConditions | None = None,
    max_holding_bars: int | None = None,
    starting_equity: str = "100",
    regime_detector: object | None = None,
) -> TradingRunner:
    recorder = OperationalRecorder(session, trading_mode=mode.value)
    return TradingRunner(
        mode=mode,
        strategy=strategy,
        risk_engine=RiskEngine(),
        recorder=recorder,
        broker=SimulatedBroker(max_holding_bars=max_holding_bars),
        config=RunConfig(starting_equity=Decimal(starting_equity)),
        market=market,
        regime_detector=regime_detector,  # type: ignore[arg-type]
    )
