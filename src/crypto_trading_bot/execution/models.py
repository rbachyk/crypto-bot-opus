"""Value objects for the paper/shadow trading loop (Phase 6).

No real exchange orders are ever placed. ``RunMode`` selects between paper
(simulated internal orders + fills + positions + trades) and shadow (theoretical
order intents + recorded decisions only). All money/price/quantity/P&L values are
:class:`decimal.Decimal`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from crypto_trading_bot.backtest.models import ExitReason
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.serialization import decimal_str


class RunMode(StrEnum):
    paper = "paper"
    shadow = "shadow"


@dataclass(frozen=True)
class OrderIntent:
    """A would-be order produced from a risk-approved proposal."""

    client_order_id: str
    symbol: str
    side: PositionSide
    order_type: str
    quantity: Decimal
    reference_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None
    strategy_name: str | None
    rationale: str


@dataclass
class SimPosition:
    """In-memory simulated position state (single position at a time)."""

    side: PositionSide
    quantity: Decimal
    entry_ref: Decimal  # reference (pre-cost) entry price
    entry_fill: Decimal  # cost-adjusted simulated fill
    stop: Decimal
    target: Decimal | None
    risk_per_unit: Decimal
    planned_rr: Decimal
    entry_index: int
    entry_time: datetime
    client_order_id: str
    order_id: str | None = None
    position_id: str | None = None
    strategy_name: str | None = None
    # Favourable high-water mark (max high for a long, min low for a short) through the PRIOR bar -
    # drives the trailing/breakeven managed stop. Initialised to the entry reference.
    high_water: Decimal | None = None


@dataclass(frozen=True)
class ExitResolution:
    exit_ref: Decimal
    reason: ExitReason
    ambiguous: bool


@dataclass(frozen=True)
class ClosedEconomics:
    """After-cost economics of a simulated/theoretical closed trade."""

    side: PositionSide
    quantity: Decimal
    entry_ref: Decimal
    entry_fill: Decimal
    exit_ref: Decimal
    exit_fill: Decimal
    gross_pnl: Decimal
    fees: Decimal
    slippage_cost: Decimal
    spread_cost: Decimal
    net_pnl: Decimal
    initial_risk: Decimal
    r_multiple: Decimal
    planned_rr: Decimal
    realized_rr: Decimal
    bars_held: int
    exit_reason: ExitReason
    ambiguous: bool


@dataclass(frozen=True)
class RunConfig:
    starting_equity: Decimal = Decimal("100")
    max_holding_bars: int | None = None
    record_no_trade: bool = True


@dataclass
class RunResult:
    """Observable summary of a paper/shadow run (also returned without a DB)."""

    mode: str
    symbol: str
    timeframe: str
    candle_count: int = 0
    entry_signals: int = 0
    accepted: int = 0
    rejected: int = 0
    no_trade: int = 0
    trades_closed: int = 0
    emergency_blocks: int = 0
    paused_blocks: int = 0
    stale_blocks: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)
    starting_equity: Decimal = Decimal("100")
    ending_equity: Decimal = Decimal("100")
    net_pnl: Decimal = Decimal("0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "candle_count": self.candle_count,
            "entry_signals": self.entry_signals,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "no_trade": self.no_trade,
            "trades_closed": self.trades_closed,
            "emergency_blocks": self.emergency_blocks,
            "paused_blocks": self.paused_blocks,
            "stale_blocks": self.stale_blocks,
            "rejections_by_reason": dict(self.rejections_by_reason),
            "starting_equity": decimal_str(self.starting_equity),
            "ending_equity": decimal_str(self.ending_equity),
            "net_pnl": decimal_str(self.net_pnl),
        }
