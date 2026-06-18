"""Value objects for the deterministic risk engine.

Inputs: :class:`TradeProposal` (what a strategy wants to do), :class:`AccountState`
(current financial state), :class:`MarketConditions` (runtime venue/data state), and
optional :class:`SymbolRules` (exchange metadata, cleanly stubbed). Output:
:class:`RiskDecision` — always explainable and always tagged with ``bot_instance_id``.

All money/price/quantity/risk values are :class:`decimal.Decimal`. No I/O here.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from crypto_trading_bot.domain.enums import PositionSide, RejectReason
from crypto_trading_bot.serialization import decimal_str

if TYPE_CHECKING:
    from crypto_trading_bot.strategies.base import Signal

_ZERO = Decimal("0")


@dataclass(frozen=True)
class TradeProposal:
    """A request to open a position. The risk engine decides if/how much."""

    symbol: str
    side: PositionSide
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None = None
    strategy_name: str | None = None
    timeframe: str | None = None
    # Optional desired risk fraction (% of equity). None -> use the engine default.
    requested_risk_pct: Decimal | None = None
    # Optional intended leverage. None -> no explicit leverage check.
    leverage: Decimal | None = None

    @classmethod
    def from_signal(
        cls,
        signal: Signal,
        *,
        symbol: str,
        entry_price: Decimal,
        strategy_name: str | None = None,
        timeframe: str | None = None,
        requested_risk_pct: Decimal | None = None,
        leverage: Decimal | None = None,
    ) -> TradeProposal:
        """Build a proposal from a strategy :class:`Signal` (integration point)."""
        if not signal.is_entry or signal.stop_loss is None:
            raise ValueError("Only entry signals with a stop loss can become proposals")
        return cls(
            symbol=symbol,
            side=PositionSide(signal.type.value),
            entry_price=entry_price,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            strategy_name=strategy_name,
            timeframe=timeframe,
            requested_risk_pct=requested_risk_pct,
            leverage=leverage,
        )


@dataclass(frozen=True)
class CarryRiskProposal:
    """A request to open a delta-neutral funding carry. The risk engine sizes the notional.

    A carry has no price stop (the spot leg cancels direction), so it is **not** sized by
    risk-at-stop. ``leg_side`` is the *perp* leg's side (short for a positive-funding carry);
    ``reference_price`` is the perp price used to convert notional to units.
    """

    symbol: str
    leg_side: PositionSide
    reference_price: Decimal
    strategy_name: str | None = None
    # Optional desired perp notional as % of equity. None -> engine default.
    requested_capital_pct: Decimal | None = None
    leverage: Decimal | None = None


@dataclass(frozen=True)
class AccountState:
    """Current account financials feeding loss/drawdown/exposure checks."""

    equity: Decimal
    available_balance: Decimal
    realized_pnl_today: Decimal = _ZERO
    realized_pnl_week: Decimal = _ZERO
    day_start_equity: Decimal | None = None
    week_start_equity: Decimal | None = None
    peak_equity: Decimal | None = None
    consecutive_losses: int = 0
    open_positions: int = 0
    open_position_symbols: frozenset[str] = frozenset()

    @classmethod
    def fresh(cls, starting_equity: Decimal) -> AccountState:
        """A clean account at ``starting_equity`` with all references seeded."""
        return cls(
            equity=starting_equity,
            available_balance=starting_equity,
            day_start_equity=starting_equity,
            week_start_equity=starting_equity,
            peak_equity=starting_equity,
        )

    @property
    def ref_day_equity(self) -> Decimal:
        return self.day_start_equity if self.day_start_equity is not None else self.equity

    @property
    def ref_week_equity(self) -> Decimal:
        return self.week_start_equity if self.week_start_equity is not None else self.equity

    @property
    def ref_peak_equity(self) -> Decimal:
        peak = self.peak_equity if self.peak_equity is not None else self.equity
        return max(peak, self.equity)


@dataclass(frozen=True)
class MarketConditions:
    """Runtime venue / data-quality state evaluated before sizing."""

    trading_enabled: bool = True
    new_entries_paused: bool = False
    emergency_stop_active: bool = False
    exchange_connected: bool = True
    data_age_seconds: float = 0.0
    spread_pct: Decimal = _ZERO  # current spread as a fraction of price
    is_mainnet: bool = False
    mainnet_trading_allowed: bool = False


@dataclass(frozen=True)
class SymbolRules:
    """Exchange trading metadata (stub). Zero values mean 'no constraint'."""

    min_order_qty: Decimal = _ZERO
    qty_step: Decimal = _ZERO
    min_notional: Decimal = _ZERO


@dataclass(frozen=True)
class RiskDecision:
    """The risk engine's explainable verdict on a proposal."""

    approved: bool
    bot_instance_id: str
    symbol: str
    side: PositionSide
    reason: RejectReason | None = None
    detail: str = ""
    approved_quantity: Decimal | None = None
    risk_amount: Decimal | None = None
    stop_distance: Decimal | None = None
    notional: Decimal | None = None
    leverage: Decimal | None = None

    def __post_init__(self) -> None:
        if self.approved and self.reason is not None:
            raise ValueError("An approved RiskDecision must not carry a reject reason")
        if not self.approved and self.reason is None:
            raise ValueError("A rejected RiskDecision must carry a reject reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "bot_instance_id": self.bot_instance_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "reason": self.reason.value if self.reason else None,
            "detail": self.detail,
            "approved_quantity": decimal_str(self.approved_quantity),
            "risk_amount": decimal_str(self.risk_amount),
            "stop_distance": decimal_str(self.stop_distance),
            "notional": decimal_str(self.notional),
            "leverage": decimal_str(self.leverage),
        }
