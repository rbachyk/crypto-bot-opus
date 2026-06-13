"""Backtest value objects: config, trade record, exit reasons, ambiguity policy.

All money/price/quantity/fee/P&L/risk values are :class:`decimal.Decimal`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class ExitReason(StrEnum):
    stop_loss = "stop_loss"
    take_profit = "take_profit"
    time_exit = "time_exit"
    end_of_data = "end_of_data"


class AmbiguityPolicy(StrEnum):
    """How to resolve a candle where BOTH stop and target are touched.

    ``conservative_stop_first`` assumes the worst case (stop filled first) and flags
    the trade ``ambiguous`` — OHLCV cannot tell us the true intrabar order, so we
    never assume the favorable outcome.
    """

    conservative_stop_first = "conservative_stop_first"


@dataclass(frozen=True)
class BacktestConfig:
    starting_equity: Decimal = Decimal("100")
    risk_per_trade_pct: Decimal = Decimal("0.5")
    max_leverage: Decimal = Decimal("2")
    max_holding_bars: int | None = None
    qty_precision: Decimal = Decimal("0.000001")
    ambiguity_policy: AmbiguityPolicy = AmbiguityPolicy.conservative_stop_first

    @classmethod
    def from_settings(cls, settings: Any, **overrides: Any) -> BacktestConfig:
        base: dict[str, Any] = {
            "starting_equity": Decimal(str(settings.account_starting_capital_usd)),
            "risk_per_trade_pct": Decimal(str(settings.risk_per_trade_pct)),
            "max_leverage": Decimal(str(settings.max_leverage)),
        }
        base.update(overrides)
        return cls(**base)


@dataclass(frozen=True)
class BacktestTrade:
    """A single closed trade with full, after-cost economics."""

    symbol: str
    timeframe: str
    side: str  # "long" | "short"
    entry_time: datetime
    exit_time: datetime
    entry_price: Decimal  # fill price (cost-adjusted)
    exit_price: Decimal  # fill price (cost-adjusted)
    quantity: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    gross_pnl: Decimal  # reference (pre-cost) P&L
    fees: Decimal
    slippage_cost: Decimal
    spread_cost: Decimal
    net_pnl: Decimal  # after fees + slippage + spread
    initial_risk: Decimal  # planned $ risk at stop
    r_multiple: Decimal  # net_pnl / initial_risk
    planned_rr: Decimal
    realized_rr: Decimal
    bars_held: int
    exit_reason: ExitReason
    ambiguous: bool
    rationale: str = ""

    @property
    def is_win(self) -> bool:
        return self.net_pnl > 0

    @property
    def holding_seconds(self) -> float:
        return (self.exit_time - self.entry_time).total_seconds()

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "side": self.side,
            "entry_time": self.entry_time.isoformat(),
            "exit_time": self.exit_time.isoformat(),
            "entry_price": str(self.entry_price),
            "exit_price": str(self.exit_price),
            "quantity": str(self.quantity),
            "stop_loss": str(self.stop_loss),
            "take_profit": str(self.take_profit),
            "gross_pnl": str(self.gross_pnl),
            "fees": str(self.fees),
            "slippage_cost": str(self.slippage_cost),
            "spread_cost": str(self.spread_cost),
            "net_pnl": str(self.net_pnl),
            "initial_risk": str(self.initial_risk),
            "r_multiple": str(self.r_multiple),
            "planned_rr": str(self.planned_rr),
            "realized_rr": str(self.realized_rr),
            "bars_held": self.bars_held,
            "exit_reason": self.exit_reason.value,
            "ambiguous": self.ambiguous,
            "rationale": self.rationale,
        }
