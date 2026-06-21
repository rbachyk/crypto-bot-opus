"""Multi-timeframe runner: true 5m/15m/1h/4h streams, next-bar on 5m, warmup gate, no proxy."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _m1(symbol: str, i: int, o: float, c: float, wick: float = 0.0003) -> Kline:
    hi = max(o, c) * (1 + wick)
    lo = min(o, c) * (1 - wick)
    t = _T0 + timedelta(minutes=i)
    return Kline(
        exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
        open_time=t, close_time=t + timedelta(minutes=1),
        open=D(str(round(o, 4))), high=D(str(round(hi, 4))), low=D(str(round(lo, 4))),
        close=D(str(round(c, 4))), volume=D("1"), turnover=D("100"),
    )


def _trend_1m(symbol: str, n: int, drift: float, base: float = 100.0) -> list[Kline]:
    out: list[Kline] = []
    p = base
    for i in range(n):
        nxt = p * (1 + drift)
        out.append(_m1(symbol, i, p, nxt))
        p = nxt
    return out


def _manager(symbols: list[str]) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.backtest})
    for s in symbols:
        reg.upsert(replace(reg.get(s), enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )


class _LongOnceFar(Strategy):
    """Fires one long on the first 5m bar with a far stop/target (no instant exit)."""

    name = "long_once"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if len(history) != 1:
            return FLAT
        p = history[-1].close
        return Signal(SignalType.long, stop_loss=p * D("0.98"), take_profit=p * D("1.3"))


def test_proxy_default_is_false_and_run_refuses_single_stream_with_router() -> None:
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT"]), strategies={"AAAUSDT": _LongOnceFar()},
        trading_mode=TradingMode.backtest, regime_router=RegimeRouterV2(),
    )
    assert runner.allow_single_stream_timeframe_proxy is False
    with pytest.raises(ValueError, match="multi-timeframe"):
        runner.run({"AAAUSDT": _trend_1m("AAAUSDT", 50, 0.001)})


def test_signal_at_5m_executes_no_earlier_than_next_5m_open() -> None:
    # 5m bucket 0 closes ~100; bucket 1 opens at 101 (gap up). A same-bar fill would enter at the
    # bucket-0 close; the correct next-bar fill enters at bucket 1's open = 101. (No router -> the
    # warmup gate is off, so this stays a small, fast fixture.)
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT"]), strategies={"AAAUSDT": _LongOnceFar()},
        trading_mode=TradingMode.backtest,
    )
    one_m: list[Kline] = []
    for i in range(5):  # bucket 0: minutes 0..4 around 100
        one_m.append(_m1("AAAUSDT", i, 100.0, 100.0))
    for j in range(5, 15):  # buckets 1..2: open at 101, flat
        one_m.append(_m1("AAAUSDT", j, 101.0, 101.0))
    runner.run_multi_timeframe({"AAAUSDT": one_m})
    pos = runner.brokers["AAAUSDT"].position
    assert pos is not None
    assert pos.entry_ref == D("101")  # next 5m bucket open, not the 100 signal-bar close


def test_different_symbol_start_dates_do_not_break_replay() -> None:
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT", "BBBUSDT"]),
        strategies={"AAAUSDT": _LongOnceFar(), "BBBUSDT": _LongOnceFar()},
        trading_mode=TradingMode.backtest,
    )
    aaa = _trend_1m("AAAUSDT", 60, 0.0)
    bbb = [_m1("BBBUSDT", i, 100.0, 100.0) for i in range(30, 90)]  # starts 30 minutes later
    result = runner.run_multi_timeframe({"AAAUSDT": aaa, "BBBUSDT": bbb})
    assert result.bars > 0  # replay completed across the misaligned start dates


def test_insufficient_warmup_blocks_candidate_execution() -> None:
    # With a router attached, a short history (well under the 4h/1h warmup) blocks every candidate.
    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT"]), strategies={"AAAUSDT": _LongOnceFar()},
        trading_mode=TradingMode.backtest, candidate_sink=sink, market_context_symbols=(),
        regime_router=RegimeRouterV2(), alpha_modules=PRODUCTION_MODULES,
        generate_from_alpha=False,  # legacy generate-then-score path (alpha as scorer) under test
    )
    result = runner.run_multi_timeframe({"AAAUSDT": _trend_1m("AAAUSDT", 600, 0.0005)})
    assert result.opened == 0
    assert sink.recorded
    assert all(c.hard_rejection_reason == "insufficient_history" for c in sink.recorded)


class _SpyRouter(RegimeRouterV2):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[int, int]] = []

    def update(self, symbol, timestamp, candles_15m, candles_1h, candles_5m=None):  # type: ignore[override]
        self.seen.append((len(candles_15m), len(candles_1h)))
        return super().update(symbol, timestamp, candles_15m, candles_1h, candles_5m)


def test_router_receives_true_15m_and_1h_streams_not_proxy() -> None:
    router = _SpyRouter()
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT"]), strategies={"AAAUSDT": _LongOnceFar()},
        trading_mode=TradingMode.backtest, market_context_symbols=(),
        regime_router=router, alpha_modules=PRODUCTION_MODULES,
    )
    runner.run_multi_timeframe({"AAAUSDT": _trend_1m("AAAUSDT", 600, 0.0005)})
    assert router.seen
    # A proxy would pass identical streams (equal lengths). True streams: 15m has ~3x the 1h count.
    assert any(c15 != c1h for c15, c1h in router.seen)
    last15, last1h = router.seen[-1]
    assert last15 > last1h


class _SpyStrategy(Strategy):
    name = "spy"

    def __init__(self) -> None:
        self.timeframes_seen: set[Timeframe] = set()

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if history:
            self.timeframes_seen.add(history[-1].timeframe)
        return FLAT


def test_decision_and_alpha_stream_is_true_5m() -> None:
    spy = _SpyStrategy()
    runner = PortfolioPaperRunner(
        manager=_manager(["AAAUSDT"]), strategies={"AAAUSDT": spy},
        trading_mode=TradingMode.backtest,
    )
    runner.run_multi_timeframe({"AAAUSDT": _trend_1m("AAAUSDT", 120, 0.0)})
    # The decision stream the strategy (and hence the alpha module's ctx.candles) sees is 5m.
    assert spy.timeframes_seen == {Timeframe.m5}
