"""Conservative fee / spread / slippage model.

All adjustments are **adverse** — they only ever make fills worse, never better.
This avoids optimistic OHLC assumptions. Defaults are deliberately pessimistic
(taker fees, a non-zero half-spread, and additional slippage) so backtests do not
flatter a strategy.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ConservativeCostModel:
    # Bybit USDT-perp taker fee (~0.055%); taker is the conservative choice.
    taker_fee_rate: Decimal = Decimal("0.00055")
    # Half of the bid/ask spread, as a fraction of price (~1 bp each side).
    half_spread_rate: Decimal = Decimal("0.0001")
    # Extra slippage beyond the spread, as a fraction of price (~2 bp).
    slippage_rate: Decimal = Decimal("0.0002")

    def __post_init__(self) -> None:
        for name in ("taker_fee_rate", "half_spread_rate", "slippage_rate"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")

    @property
    def adverse_rate(self) -> Decimal:
        """Combined adverse price move applied to every fill (spread + slippage)."""
        return self.half_spread_rate + self.slippage_rate

    def fill_price(self, reference_price: Decimal, *, is_buy: bool) -> Decimal:
        """Adverse fill: buys fill higher, sells fill lower, than the reference."""
        factor = Decimal("1") + self.adverse_rate if is_buy else Decimal("1") - self.adverse_rate
        return reference_price * factor

    def fee(self, notional: Decimal) -> Decimal:
        return notional * self.taker_fee_rate

    def spread_cost(self, reference_price: Decimal, quantity: Decimal) -> Decimal:
        return quantity * self.half_spread_rate * reference_price

    def slippage_cost(self, reference_price: Decimal, quantity: Decimal) -> Decimal:
        return quantity * self.slippage_rate * reference_price


# A zero-cost model is useful for testing reference (pre-cost) P&L in isolation.
ZERO_COST_MODEL = ConservativeCostModel(
    taker_fee_rate=Decimal("0"),
    half_spread_rate=Decimal("0"),
    slippage_rate=Decimal("0"),
)
