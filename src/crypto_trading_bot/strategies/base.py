"""Strategy base interface and signal types.

A :class:`Strategy` looks at the history of closed candles up to and including the
current bar and returns a :class:`Signal` describing what it would like to do on the
*next* bar. It must be **deterministic**: the same history always yields the same
signal. It performs no I/O and never places orders.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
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

    The optional metadata fields (``reason_codes``, ``features``, ``regime``,
    ``expected_move``, ``planned_rr``) let execution-aware strategies attach an
    explainable decision and a feature snapshot to **both** entry and no-trade
    (``flat``) signals. They default to empty so existing strategies are unaffected.
    """

    type: SignalType
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    rationale: str = ""
    reason_codes: tuple[str, ...] = ()
    features: Mapping[str, float | None] = field(default_factory=dict)
    regime: str | None = None
    expected_move: Decimal | None = None
    planned_rr: Decimal | None = None

    @property
    def is_entry(self) -> bool:
        return self.type in (SignalType.long, SignalType.short)


# Shared singleton for "do nothing".
FLAT = Signal(SignalType.flat)


def no_trade(
    reason_codes: Sequence[str],
    *,
    rationale: str = "",
    features: Mapping[str, float | None] | None = None,
    regime: str | None = None,
) -> Signal:
    """Build an explicit no-trade (``flat``) signal carrying reasons + a snapshot."""
    return Signal(
        type=SignalType.flat,
        rationale=rationale or (reason_codes[0] if reason_codes else ""),
        reason_codes=tuple(reason_codes),
        features=dict(features) if features else {},
        regime=regime,
    )


class Strategy(ABC):
    """Deterministic strategy interface."""

    name: str = "strategy"
    version: str = "0.1.0"
    # Strategies are never auto-enabled for demo/live. The Phase 14 router will be the
    # enforcement point; until then this declarative flag is the contract and must
    # only flip to True after the validation gates (docs/validation_gates.md) pass.
    enabled_for_live: bool = False

    def params(self) -> dict[str, str]:
        """Configurable parameters (for config-version hashing & sensitivity runs).

        Default: none. Override to expose tunable parameters as ``str`` values.
        """
        return {}

    def config_hash(self) -> str:
        """Stable 16-hex hash over name + version + ``params()`` (config version).

        Independent of the backtest cost model so a strategy's configuration can be
        identified on its own (in signals/decisions and reports).
        """
        blob = json.dumps(
            {"name": self.name, "version": self.version, "params": self.params()},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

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
