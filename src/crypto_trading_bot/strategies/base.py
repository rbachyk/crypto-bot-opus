"""Strategy base interface and signal types.

A :class:`Strategy` looks at the history of closed candles up to and including the
current bar and returns a :class:`Signal` describing what it would like to do on the
*next* bar. It must be **deterministic**: the same history always yields the same
signal. It performs no I/O and never places orders.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.domain.market_data import Kline


class SignalType(StrEnum):
    long = "long"
    short = "short"
    flat = "flat"  # no action / stay out


@dataclass(frozen=True)
class Signal:
    """A strategy's proposal for the next bar.

    For entries (``long``/``short``) ``stop_loss`` and ``take_profit`` are absolute
    prices. The risk engine has final authority in later phases; here the backtester
    consumes the proposal directly.
    """

    type: SignalType
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    rationale: str = ""

    @property
    def is_entry(self) -> bool:
        return self.type in (SignalType.long, SignalType.short)


# Shared singleton for "do nothing".
FLAT = Signal(SignalType.flat)


class Strategy(ABC):
    """Deterministic strategy interface."""

    name: str = "strategy"
    version: str = "0.1.0"

    def params(self) -> dict[str, str]:
        """Configurable parameters (for config-version hashing & sensitivity runs).

        Default: none. Override to expose tunable parameters as ``str`` values.
        """
        return {}

    @property
    @abstractmethod
    def warmup(self) -> int:
        """Number of candles required before the strategy can emit a signal."""
        raise NotImplementedError

    @abstractmethod
    def evaluate(self, history: Sequence[Kline]) -> Signal:
        """Return a :class:`Signal` for the next bar given closed-candle ``history``.

        ``history`` is ordered oldest→newest and ends at the current closed candle.
        Implementations must not look ahead and must be deterministic.
        """
        raise NotImplementedError
