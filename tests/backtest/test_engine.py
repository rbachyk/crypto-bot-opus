"""Backtest engine: determinism, costs, ambiguity, exits, invalid/empty input."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

import pytest

from crypto_trading_bot.backtest.costs import ZERO_COST_MODEL, ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine, BacktestError, BacktestResult
from crypto_trading_bot.backtest.models import BacktestConfig, ExitReason
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline

MIN = 60_000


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


def _run(strategy: Strategy, candles: list[Kline], **cfg: object) -> BacktestResult:
    config = BacktestConfig(
        starting_equity=Decimal("100"),
        risk_per_trade_pct=Decimal("0.5"),
        max_leverage=Decimal("2"),
        **cfg,  # type: ignore[arg-type]
    )
    return BacktestEngine(strategy, cost_model=ZERO_COST_MODEL, config=config).run(candles)


def test_entry_executes_on_next_bar_open() -> None:
    # Signal fires on candle 0; entry must happen at candle 1's open (no lookahead).
    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "101", "112", "101", "111"),  # entry at open=101, target 110 hit
    ]
    result = _run(OneShotStrategy(1, sig), candles)
    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.entry_time == candles[1].open_time
    assert t.entry_price == Decimal("101")  # zero-cost fill == open


def test_r_multiple_equals_planned_rr_with_zero_cost() -> None:
    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "110", "100", "105"),  # entry open=100, target 110 hit
    ]
    t = _run(OneShotStrategy(1, sig), candles).trades[0]
    assert t.exit_reason is ExitReason.take_profit
    # entry 100, stop 95 (risk 5), target 110 (reward 10) -> RR 2, net R 2 (no costs)
    assert t.planned_rr == Decimal("2")
    assert t.realized_rr == Decimal("2")
    assert t.r_multiple == Decimal("2")
    assert t.net_pnl == t.gross_pnl  # zero cost


def test_fees_reduce_net_pnl() -> None:
    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "110", "100", "105"),
    ]
    cfg = BacktestConfig(
        starting_equity=Decimal("100"), risk_per_trade_pct=Decimal("0.5"), max_leverage=Decimal("2")
    )
    zero = BacktestEngine(OneShotStrategy(1, sig), cost_model=ZERO_COST_MODEL, config=cfg).run(
        candles
    )
    costed = BacktestEngine(
        OneShotStrategy(1, sig), cost_model=ConservativeCostModel(), config=cfg
    ).run(candles)
    assert costed.metrics.total_fees > 0
    assert costed.trades[0].net_pnl < zero.trades[0].net_pnl


def test_slippage_affects_net_pnl() -> None:
    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "110", "100", "105"),
    ]
    cfg = BacktestConfig(
        starting_equity=Decimal("100"), risk_per_trade_pct=Decimal("0.5"), max_leverage=Decimal("2")
    )
    no_slip = ConservativeCostModel(
        taker_fee_rate=Decimal("0"), half_spread_rate=Decimal("0"), slippage_rate=Decimal("0")
    )
    with_slip = ConservativeCostModel(
        taker_fee_rate=Decimal("0"), half_spread_rate=Decimal("0"), slippage_rate=Decimal("0.001")
    )
    a = BacktestEngine(OneShotStrategy(1, sig), cost_model=no_slip, config=cfg).run(candles)
    b = BacktestEngine(OneShotStrategy(1, sig), cost_model=with_slip, config=cfg).run(candles)
    assert b.metrics.total_slippage > 0
    assert b.trades[0].net_pnl < a.trades[0].net_pnl


def test_intrabar_conflict_is_resolved_conservatively() -> None:
    # Candle touches BOTH stop and target -> assume stop first, flag ambiguous.
    sig = Signal(SignalType.long, Decimal("95"), Decimal("110"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "115", "90", "100"),  # high>=110 AND low<=95
    ]
    t = _run(OneShotStrategy(1, sig), candles).trades[0]
    assert t.exit_reason is ExitReason.stop_loss
    assert t.ambiguous is True
    assert t.net_pnl < 0  # forced to the stop (loss)


def test_time_exit() -> None:
    sig = Signal(SignalType.long, Decimal("90"), Decimal("120"), "x")  # neither hit
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "101", "99", "100"),  # entry bar, bars_held=0
        candle(2, "100", "101", "99", "100"),  # bars_held=1 -> time exit at close
    ]
    t = _run(OneShotStrategy(1, sig), candles, max_holding_bars=1).trades[0]
    assert t.exit_reason is ExitReason.time_exit


def test_open_position_closed_at_end_of_data() -> None:
    sig = Signal(SignalType.long, Decimal("90"), Decimal("120"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "101", "99", "100"),  # entry, never hits stop/target
    ]
    t = _run(OneShotStrategy(1, sig), candles).trades[0]
    assert t.exit_reason is ExitReason.end_of_data


def test_short_trade_mechanics() -> None:
    sig = Signal(SignalType.short, Decimal("105"), Decimal("90"), "x")
    candles = [
        candle(0, "100", "100", "100", "100"),
        candle(1, "100", "100", "88", "92"),  # low<=90 target hit for short
    ]
    t = _run(OneShotStrategy(1, sig), candles).trades[0]
    assert t.side == "short"
    assert t.exit_reason is ExitReason.take_profit
    assert t.net_pnl > 0


def test_deterministic_output_on_fixture() -> None:
    strat = MovingAverageTrendPullback(fast_period=3, slow_period=5)
    closes = ["100", "102", "104", "106", "108", "101", "105", "108", "110", "104", "112"]
    candles = [
        make_kline(
            open_ms=i * MIN, open=c, high=str(Decimal(c) + 5), low=str(Decimal(c) - 5), close=c
        )
        for i, c in enumerate(closes)
    ]
    r1 = BacktestEngine(strat, config=BacktestConfig()).run(candles)
    r2 = BacktestEngine(strat, config=BacktestConfig()).run(candles)
    assert r1.to_dict() == r2.to_dict()


def test_empty_input_is_safe() -> None:
    result = _run(MovingAverageTrendPullback(), [])
    assert result.candle_count == 0
    assert result.metrics.trade_count == 0


def test_invalid_mixed_symbol_rejected() -> None:
    candles = [
        make_kline(open_ms=0, symbol="ETHUSDT"),
        make_kline(open_ms=MIN, symbol="BTCUSDT"),
    ]
    with pytest.raises(BacktestError):
        BacktestEngine(MovingAverageTrendPullback()).run(candles)


def test_invalid_unsorted_rejected() -> None:
    candles = [make_kline(open_ms=2 * MIN), make_kline(open_ms=MIN)]
    with pytest.raises(BacktestError):
        BacktestEngine(MovingAverageTrendPullback()).run(candles)
