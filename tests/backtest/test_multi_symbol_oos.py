"""Multi-symbol OOS split: in/out segments + Gate A applied to the combined OOS metrics."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.backtest.gate_a import GateACriteria
from crypto_trading_bot.backtest.multi_symbol import run_multi_symbol_oos
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _k(symbol: str, i: int, close: str) -> Kline:
    c = D(close)
    return Kline(
        exchange=Exchange.bybit,
        symbol=symbol,
        timeframe=Timeframe.h1,
        open_time=_T0 + timedelta(hours=i),
        close_time=_T0 + timedelta(hours=i + 1),
        open=c,
        high=c * D("1.004"),
        low=c * D("0.996"),
        close=c,
        volume=D("1"),
    )


class _EveryOtherLong(Strategy):
    """Enters long on even bars with a 1% stop / 2% target — produces several trades."""

    name = "stub"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if (len(history) - 1) % 6 != 0:
            return Signal(SignalType.flat)
        p = history[-1].close
        return Signal(SignalType.long, stop_loss=p * D("0.99"), take_profit=p * D("1.02"))


def _manager() -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    for s in ("ETHUSDT", "BTCUSDT"):
        reg.upsert(
            replace(
                reg.get(s), enabled=True, allowed_trading_modes=frozenset({TradingMode.backtest})
            )
        )
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9,
            max_total_open_positions=9,
            max_total_risk_pct=D("999"),
            max_correlated_risk_pct=D("999"),
        ),
    )


def _series(symbol: str, base: int, n: int) -> list[Kline]:
    # Gentle uptrend so the long+target strategy wins → realistic combined trades.
    return [_k(symbol, i, str(base + i)) for i in range(n)]


def test_oos_reports_monotonic_progress_to_one() -> None:
    eth = _series("ETHUSDT", 100, 60)
    btc = _series("BTCUSDT", 200, 60)
    seen: list[float] = []
    run_multi_symbol_oos(
        manager=_manager(),
        strategies={"ETHUSDT": _EveryOtherLong(), "BTCUSDT": _EveryOtherLong()},
        candles_by_symbol={"ETHUSDT": eth, "BTCUSDT": btc},
        trading_mode=TradingMode.backtest,
        oos_fraction=D("0.3"),
        progress_cb=seen.append,
    )
    assert seen  # progress was reported across the three passes
    assert all(0.0 <= f <= 1.0 for f in seen)
    assert seen == sorted(seen)  # non-decreasing
    assert seen[-1] == 1.0  # ends complete


def test_oos_reports_live_partial_stats_during_full_pass() -> None:
    eth = _series("ETHUSDT", 100, 90)
    btc = _series("BTCUSDT", 200, 90)
    seen: list[tuple[int, Decimal]] = []
    res = run_multi_symbol_oos(
        manager=_manager(),
        strategies={"ETHUSDT": _EveryOtherLong(), "BTCUSDT": _EveryOtherLong()},
        candles_by_symbol={"ETHUSDT": eth, "BTCUSDT": btc},
        trading_mode=TradingMode.backtest,
        oos_fraction=D("0.3"),
        stats_cb=lambda n, net: seen.append((n, net)),
    )
    assert seen  # partial stats were reported during the run
    counts = [n for n, _ in seen]
    assert counts == sorted(counts)  # trade count only grows
    # The last partial count approaches the final full-pass trade count.
    assert counts[-1] <= res.full.combined.trade_count


def test_oos_split_runs_three_segments_and_gates() -> None:
    eth = _series("ETHUSDT", 100, 60)
    btc = _series("BTCUSDT", 200, 60)
    res = run_multi_symbol_oos(
        manager=_manager(),
        strategies={"ETHUSDT": _EveryOtherLong(), "BTCUSDT": _EveryOtherLong()},
        candles_by_symbol={"ETHUSDT": eth, "BTCUSDT": btc},
        trading_mode=TradingMode.backtest,
        oos_fraction=D("0.3"),
    )
    # Full = in-sample + out-of-sample (trade counts add up by the split).
    assert res.full.combined.trade_count >= res.out_of_sample.combined.trade_count
    assert (
        res.in_sample.combined.trade_count + res.out_of_sample.combined.trade_count
        == res.full.combined.trade_count
    )
    # Gate evaluated on COMBINED OOS metrics.
    assert isinstance(res.gate.passed, bool)
    d = res.to_dict()
    assert set(d) == {"oos_fraction", "full", "in_sample", "out_of_sample", "gate"}
    assert "failed_reasons" in d["gate"]


def test_oos_gate_fails_with_too_few_trades() -> None:
    # A tiny window → too few OOS trades → the sample-size check fails.
    eth = _series("ETHUSDT", 100, 30)
    res = run_multi_symbol_oos(
        manager=_manager(),
        strategies={"ETHUSDT": _EveryOtherLong()},
        candles_by_symbol={"ETHUSDT": eth},
        trading_mode=TradingMode.backtest,
        criteria=GateACriteria(min_oos_trades=30),
    )
    assert res.gate.passed is False
    assert "sufficient_oos_trades" in res.gate.failed_reasons
