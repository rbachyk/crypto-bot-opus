"""Multi-symbol runner timing: no same-bar fills, next-bar entry, ranked selection, risk gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _k(symbol: str, i: int, *, open_: str, close: str, high: str, low: str) -> Kline:
    t = _T0 + timedelta(hours=i)
    return Kline(
        exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.h1,
        open_time=t, close_time=t + timedelta(hours=1),
        open=D(open_), high=D(high), low=D(low), close=D(close), volume=D("1"),
    )


class _LongOnFirstBar(Strategy):
    """Fires a single long on the first eligible bar with a far stop/target (no instant exit)."""

    name = "long_first_bar"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if len(history) != 1:
            return FLAT
        price = history[-1].close
        # 1% stop (accepted by the risk engine) + a far target so the position simply holds.
        return Signal(SignalType.long, stop_loss=price * D("0.99"), take_profit=price * D("1.5"))


class _AlwaysLongWhileFlat(Strategy):
    """Proposes a long whenever evaluated (the runner only asks flat symbols), wide stop/target."""

    name = "always_long_while_flat"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        price = history[-1].close
        return Signal(SignalType.long, stop_loss=price * D("0.98"), take_profit=price * D("1.5"))


def _manager(symbols: list[str], *, max_total_risk_pct: str = "9") -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D(max_total_risk_pct), max_correlated_risk_pct=D("9"),
        ),
    )


def test_signal_on_bar_i_cannot_fill_on_the_same_bar() -> None:
    # Only one candle exists: the strategy fires at bar 0, but there is no next bar to fill on, so
    # nothing opens. This is the no-same-bar-execution contract, stated as a runtime guarantee.
    runner = PortfolioPaperRunner(
        manager=_manager(["ETHUSDT"]), strategies={"ETHUSDT": _LongOnFirstBar()},
        trading_mode=TradingMode.backtest,
    )
    one = [_k("ETHUSDT", 0, open_="100", close="100", high="100", low="100")]
    result = runner.run({"ETHUSDT": one})
    assert result.candidates_generated >= 1  # the signal WAS generated
    assert result.opened == 0  # but it could not fill on its own bar
    assert not runner.brokers["ETHUSDT"].has_position()


def test_entry_fills_at_next_bar_open_not_signal_bar_close() -> None:
    # Bar 0 close = 100 (signal). Bar 1 opens at 101. A same-bar fill would enter at the 100 close;
    # the correct next-bar fill enters at bar 1's open = 101.
    runner = PortfolioPaperRunner(
        manager=_manager(["ETHUSDT"]), strategies={"ETHUSDT": _LongOnFirstBar()},
        trading_mode=TradingMode.backtest,
    )
    eth = [
        _k("ETHUSDT", 0, open_="100", close="100", high="100.5", low="99.5"),
        _k("ETHUSDT", 1, open_="101", close="101", high="101.5", low="100.5"),
        _k("ETHUSDT", 2, open_="101", close="101", high="101.5", low="100.5"),
    ]
    runner.run({"ETHUSDT": eth})
    pos = runner.brokers["ETHUSDT"].position
    assert pos is not None
    assert pos.entry_ref == D("101")  # next-bar open, NOT the 100 signal-bar close
    assert pos.entry_time == _T0 + timedelta(hours=1)  # bar 1, not bar 0


def test_ranked_selection_opens_the_two_symbols_across_cycles() -> None:
    # Both symbols want in; max 1 new per cycle means they open on successive cycles (ranked).
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT", "BBBUSDT"]),
        strategies={"AAAUSDT": _AlwaysLongWhileFlat(), "BBBUSDT": _AlwaysLongWhileFlat()},
        trading_mode=TradingMode.backtest,
    )
    bars = {
        s: [_k(s, i, open_="100", close="100", high="100.5", low="99.6") for i in range(5)]
        for s in ("AAAUSDT", "BBBUSDT")
    }
    result = runner.run(bars)
    assert result.opened == 2
    assert result.candidates_generated >= 2


def test_portfolio_risk_gate_still_blocks_excess_risk() -> None:
    # A near-zero total-risk budget must make the portfolio manager reject the entry at fill time.
    runner = PortfolioPaperRunner(
        manager=_manager(["ETHUSDT"], max_total_risk_pct="0.0000001"),
        strategies={"ETHUSDT": _LongOnFirstBar()},
        trading_mode=TradingMode.backtest,
    )
    eth = [_k("ETHUSDT", i, open_="100", close="100", high="101", low="99") for i in range(3)]
    result = runner.run({"ETHUSDT": eth})
    assert result.opened == 0
    assert result.rejected >= 1  # risk gate blocked it
    assert not runner.brokers["ETHUSDT"].has_position()
