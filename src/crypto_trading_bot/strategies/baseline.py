"""Baseline strategy: moving-average trend filter with pullback entry.

This is a **baseline for system validation only** — a simple, fully deterministic,
easy-to-inspect rule used to exercise the backtest framework. It is *not* tuned for
profitability and positive backtest results do not imply live edge.

Rule (long; short is the mirror image):

* Trend filter: fast SMA above slow SMA ⇒ uptrend.
* Pullback entry: in an uptrend, enter long when the latest close dips to/under the
  fast SMA (a pullback within the trend).
* Stop/target: a fixed fractional stop below entry and a target at ``reward_rr``
  times the stop distance above entry.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy


def simple_moving_average(values: Sequence[Decimal], period: int) -> Decimal:
    """Deterministic Decimal SMA of the last ``period`` values."""
    if period <= 0:
        raise ValueError("period must be positive")
    if len(values) < period:
        raise ValueError("not enough values for the requested period")
    window = values[-period:]
    return sum(window, Decimal("0")) / Decimal(period)


class MovingAverageTrendPullback(Strategy):
    name = "ma_trend_pullback"

    def __init__(
        self,
        *,
        fast_period: int = 10,
        slow_period: int = 30,
        stop_pct: Decimal = Decimal("0.01"),
        reward_rr: Decimal = Decimal("2"),
        allow_short: bool = True,
    ) -> None:
        if fast_period <= 0 or slow_period <= 0:
            raise ValueError("periods must be positive")
        if fast_period >= slow_period:
            raise ValueError("fast_period must be < slow_period")
        if stop_pct <= 0:
            raise ValueError("stop_pct must be positive")
        if reward_rr <= 0:
            raise ValueError("reward_rr must be positive")
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.stop_pct = stop_pct
        self.reward_rr = reward_rr
        self.allow_short = allow_short

    def params(self) -> dict[str, str]:
        return {
            "fast_period": str(self.fast_period),
            "slow_period": str(self.slow_period),
            "stop_pct": str(self.stop_pct),
            "reward_rr": str(self.reward_rr),
            "allow_short": str(self.allow_short),
        }

    @property
    def warmup(self) -> int:
        return self.slow_period

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        if len(history) < self.warmup:
            return FLAT

        closes = [k.close for k in history]
        fast = simple_moving_average(closes, self.fast_period)
        slow = simple_moving_average(closes, self.slow_period)
        close = closes[-1]

        if fast > slow and close < fast:
            stop = close * (Decimal("1") - self.stop_pct)
            target = close * (Decimal("1") + self.stop_pct * self.reward_rr)
            return Signal(SignalType.long, stop, target, "uptrend pullback")

        if self.allow_short and fast < slow and close > fast:
            stop = close * (Decimal("1") + self.stop_pct)
            target = close * (Decimal("1") - self.stop_pct * self.reward_rr)
            return Signal(SignalType.short, stop, target, "downtrend pullback")

        return FLAT
