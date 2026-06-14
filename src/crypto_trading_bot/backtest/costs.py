"""Conservative, explicit, configurable cost model (Phase 4 + Phase 10).

All adjustments are **adverse** — they only ever make fills/results worse, never
better. This avoids optimistic OHLC assumptions. Costs are explicit and separable:
fees (maker/taker), spread, slippage, and an optional funding estimate.

Rates are stored as fractions of price/notional; configure them in **bps** via
:meth:`ConservativeCostModel.from_bps`. Defaults are deliberately pessimistic and
match a Bybit USDT-perp taker profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

_BPS = Decimal("10000")
_EIGHT_HOURS_SECONDS = Decimal("28800")  # Bybit funding interval


@dataclass(frozen=True)
class ConservativeCostModel:
    # Bybit USDT-perp taker fee (~5.5 bps); taker is the conservative default.
    taker_fee_rate: Decimal = Decimal("0.00055")
    # Maker fee (~2 bps); used only for limit fills (when modeled).
    maker_fee_rate: Decimal = Decimal("0.0002")
    # Half of the bid/ask spread, as a fraction of price (~1 bp each side).
    half_spread_rate: Decimal = Decimal("0.0001")
    # Extra slippage beyond the spread, as a fraction of price (~2 bps).
    slippage_rate: Decimal = Decimal("0.0002")
    # Funding rate per 8h interval (fraction of notional). Conservative: always a
    # cost. Default 0 — set it to estimate funding drag on held positions.
    funding_rate_8h: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for name in (
            "taker_fee_rate",
            "maker_fee_rate",
            "half_spread_rate",
            "slippage_rate",
            "funding_rate_8h",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")

    @classmethod
    def from_bps(
        cls,
        *,
        taker_fee_bps: Decimal | str = "5.5",
        maker_fee_bps: Decimal | str = "2",
        spread_bps: Decimal | str = "2",
        slippage_bps: Decimal | str = "2",
        funding_bps_per_8h: Decimal | str = "0",
    ) -> ConservativeCostModel:
        """Build from basis points (``spread_bps`` is the FULL bid/ask spread)."""
        return cls(
            taker_fee_rate=Decimal(str(taker_fee_bps)) / _BPS,
            maker_fee_rate=Decimal(str(maker_fee_bps)) / _BPS,
            half_spread_rate=(Decimal(str(spread_bps)) / Decimal("2")) / _BPS,
            slippage_rate=Decimal(str(slippage_bps)) / _BPS,
            funding_rate_8h=Decimal(str(funding_bps_per_8h)) / _BPS,
        )

    @property
    def adverse_rate(self) -> Decimal:
        """Combined adverse price move applied to every fill (spread + slippage)."""
        return self.half_spread_rate + self.slippage_rate

    def fill_price(self, reference_price: Decimal, *, is_buy: bool) -> Decimal:
        """Adverse fill: buys fill higher, sells fill lower, than the reference."""
        factor = Decimal("1") + self.adverse_rate if is_buy else Decimal("1") - self.adverse_rate
        return reference_price * factor

    def fee(self, notional: Decimal, *, maker: bool = False) -> Decimal:
        rate = self.maker_fee_rate if maker else self.taker_fee_rate
        return notional * rate

    def spread_cost(self, reference_price: Decimal, quantity: Decimal) -> Decimal:
        return quantity * self.half_spread_rate * reference_price

    def slippage_cost(self, reference_price: Decimal, quantity: Decimal) -> Decimal:
        return quantity * self.slippage_rate * reference_price

    def funding_cost(self, notional: Decimal, holding_seconds: float | Decimal) -> Decimal:
        """Conservative funding estimate: always a cost, pro-rated over holding time.

        ``funding_cost = notional * funding_rate_8h * holding_seconds / 8h``. We do
        not credit favorable funding (direction is unknown in a backtest).
        """
        if self.funding_rate_8h == 0:
            return Decimal("0")
        seconds = Decimal(str(holding_seconds))
        return notional * self.funding_rate_8h * (seconds / _EIGHT_HOURS_SECONDS)

    def signature(self) -> dict[str, Any]:
        """Deterministic cost configuration (for config-version hashing/reporting)."""
        return {
            "taker_fee_rate": str(self.taker_fee_rate),
            "maker_fee_rate": str(self.maker_fee_rate),
            "half_spread_rate": str(self.half_spread_rate),
            "slippage_rate": str(self.slippage_rate),
            "funding_rate_8h": str(self.funding_rate_8h),
        }


# A zero-cost model is useful for testing reference (pre-cost) P&L in isolation.
ZERO_COST_MODEL = ConservativeCostModel(
    taker_fee_rate=Decimal("0"),
    maker_fee_rate=Decimal("0"),
    half_spread_rate=Decimal("0"),
    slippage_rate=Decimal("0"),
    funding_rate_8h=Decimal("0"),
)
