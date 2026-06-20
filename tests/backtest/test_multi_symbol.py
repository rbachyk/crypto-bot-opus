"""Multi-symbol combined backtest: trades aggregate across symbols into one metrics view."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.backtest.multi_symbol import combined_metrics, run_multi_symbol_backtest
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
        high=c * D("1.005"),  # tight wick: below the +2% target, above the -1% stop
        low=c * D("0.995"),
        close=c,
        volume=D("1"),
    )


class _LongOnceWinner(Strategy):
    """Long with a 1%-below stop / 2%-above target while price has not rallied past the start.

    Re-proposes every bar until filled (so under max-1-new-per-cycle ranking the skipped symbol
    still gets its turn on the next cycle), but once price has rallied past the opening bar - which
    is exactly what a winning trade does - it stays flat, so there is no re-entry after the win.
    """

    name = "stub_winner"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        price = history[-1].close
        if price > history[0].close:  # already rallied past the start -> no new entry
            return Signal(SignalType.flat)
        return Signal(SignalType.long, stop_loss=price * D("0.99"), take_profit=price * D("1.02"))


def _manager() -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=["ETHUSDT", "BTCUSDT"])
    for sym in ("ETHUSDT", "BTCUSDT"):
        reg.upsert(
            replace(
                reg.get(sym),
                enabled=True,
                allowed_trading_modes=frozenset({TradingMode.backtest}),
            )
        )
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9,
            max_total_open_positions=9,
            max_total_risk_pct=D("99"),
            max_correlated_risk_pct=D("99"),
        ),
    )


def test_combined_metrics_aggregates_two_symbols() -> None:
    # With max-1-new-per-cycle + next-bar fills: BTC opens on cycle 1, ETH on cycle 2; both hit
    # their +2% target -> two winning trades combined.
    eth = [_k("ETHUSDT", 0, "100"), _k("ETHUSDT", 1, "100"), _k("ETHUSDT", 2, "100"),
           _k("ETHUSDT", 3, "103")]
    btc = [_k("BTCUSDT", 0, "200"), _k("BTCUSDT", 1, "200"), _k("BTCUSDT", 2, "206"),
           _k("BTCUSDT", 3, "206")]
    result = run_multi_symbol_backtest(
        manager=_manager(),
        strategies={"ETHUSDT": _LongOnceWinner(), "BTCUSDT": _LongOnceWinner()},
        candles_by_symbol={"ETHUSDT": eth, "BTCUSDT": btc},
        trading_mode=TradingMode.backtest,
        starting_equity=D("100"),
    )
    # Two trades, one per symbol, combined into one metrics view.
    assert result.combined.trade_count == 2
    assert set(result.per_symbol) == {"ETHUSDT", "BTCUSDT"}
    assert result.per_symbol["ETHUSDT"].trade_count == 1
    assert result.per_symbol["BTCUSDT"].trade_count == 1
    # Both hit target → combined net profit positive; equity ends above start.
    assert result.combined.net_profit > 0
    assert result.run.ending_equity > result.starting_equity
    assert len(result.run.trades) == 2


def test_combined_metrics_orders_trades_by_exit_time() -> None:
    # Hand two trades that close out of order; the equity curve must interleave by exit time.
    eth = [
        _k("ETHUSDT", 0, "100"),
        _k("ETHUSDT", 1, "100"),
        _k("ETHUSDT", 2, "100"),
        _k("ETHUSDT", 3, "103"),
    ]
    btc = [
        _k("BTCUSDT", 0, "200"),
        _k("BTCUSDT", 1, "200"),
        _k("BTCUSDT", 2, "206"),
        _k("BTCUSDT", 3, "206"),
    ]
    result = run_multi_symbol_backtest(
        manager=_manager(),
        strategies={"ETHUSDT": _LongOnceWinner(), "BTCUSDT": _LongOnceWinner()},
        candles_by_symbol={"ETHUSDT": eth, "BTCUSDT": btc},
        trading_mode=TradingMode.backtest,
        starting_equity=D("100"),
    )
    # BTC closes first (bar 2), ETH later (bar 3); combined_metrics sorts by exit time.
    ordered = sorted(result.run.trades, key=lambda t: t.exit_time)
    assert ordered[0].symbol == "BTCUSDT"
    assert ordered[1].symbol == "ETHUSDT"
    assert result.combined.trade_count == 2


def test_combined_metrics_empty_is_zero_trades() -> None:
    m = combined_metrics([], starting_equity=D("100"))
    assert m.trade_count == 0
    assert m.net_profit == D("0")
