"""Phase 10 engine behaviour: funding in net P&L, versioning, R from net P&L."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.backtest.costs import ZERO_COST_MODEL, ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.models import BacktestConfig, ExitReason
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from tests.conftest import make_kline

D = Decimal
MIN = 60_000


def candle(i: int, o: str, h: str, low: str, c: str) -> Kline:
    return make_kline(open_ms=i * MIN, open=o, high=h, low=low, close=c)


class OneShot(Strategy):
    name = "oneshot"
    version = "9.9.9"

    def __init__(self, fire_len: int, signal: Signal) -> None:
        self.fire_len = fire_len
        self.signal = signal

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return self.signal if len(history) == self.fire_len else FLAT


_CFG = BacktestConfig(starting_equity=D("100"), risk_per_trade_pct=D("0.5"), max_leverage=D("2"))


def _winning_long() -> list[Kline]:
    return [candle(0, "100", "100", "100", "100"), candle(1, "100", "110", "100", "105")]


def test_funding_reduces_net_pnl() -> None:
    sig = Signal(SignalType.long, D("95"), D("110"), "x")
    funding_only = ConservativeCostModel(
        taker_fee_rate=D("0"),
        maker_fee_rate=D("0"),
        half_spread_rate=D("0"),
        slippage_rate=D("0"),
        funding_rate_8h=D("0.001"),
    )
    res = BacktestEngine(OneShot(1, sig), cost_model=funding_only, config=_CFG).run(_winning_long())
    t = res.trades[0]
    assert t.funding > 0
    assert t.net_pnl == t.gross_pnl - t.funding  # only funding subtracted
    assert res.metrics.total_funding == t.funding


def test_version_fields_propagate() -> None:
    sig = Signal(SignalType.long, D("95"), D("110"), "x")
    res = BacktestEngine(OneShot(1, sig), cost_model=ZERO_COST_MODEL, config=_CFG).run(
        _winning_long()
    )
    t = res.trades[0]
    assert t.strategy_name == "oneshot"
    assert t.strategy_version == "9.9.9"
    assert t.config_version and t.config_version == res.config_version
    assert res.strategy_version == "9.9.9"


def test_config_version_changes_with_params() -> None:
    candles = [
        make_kline(open_ms=i * MIN, open=str(c), high=str(c + 5), low=str(c - 5), close=str(c))
        for i, c in enumerate(range(100, 130))
    ]
    v1 = BacktestEngine(MovingAverageTrendPullback(fast_period=3, slow_period=5)).run(candles)
    v2 = BacktestEngine(MovingAverageTrendPullback(fast_period=4, slow_period=5)).run(candles)
    assert v1.config_version != v2.config_version


def test_r_multiple_is_net_over_initial_risk_not_gross() -> None:
    sig = Signal(SignalType.long, D("95"), D("110"), "x")
    # Real costs so gross != net.
    res = BacktestEngine(OneShot(1, sig), cost_model=ConservativeCostModel(), config=_CFG).run(
        _winning_long()
    )
    t = res.trades[0]
    assert t.r_multiple is not None
    assert t.r_multiple == t.net_pnl / t.initial_risk
    assert t.r_multiple != t.gross_pnl / t.initial_risk  # NOT computed from gross


def test_intrabar_conflict_resolves_to_stop_no_target_first() -> None:
    sig = Signal(SignalType.long, D("95"), D("110"), "x")
    # Candle touches BOTH stop and target.
    candles = [candle(0, "100", "100", "100", "100"), candle(1, "100", "115", "90", "100")]
    t = (
        BacktestEngine(OneShot(1, sig), cost_model=ZERO_COST_MODEL, config=_CFG)
        .run(candles)
        .trades[0]
    )
    assert t.exit_reason is ExitReason.stop_loss  # never assumes target-first
    assert t.ambiguous is True
    assert t.net_pnl < 0  # forced to the (losing) stop
