"""Backtest value objects: config, trade record, exit reasons, ambiguity policy.

All money/price/quantity/fee/P&L/risk values are :class:`decimal.Decimal`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from crypto_trading_bot.serialization import decimal_str


class ExitReason(StrEnum):
    """Why a backtest position was closed (the fill model's outcome).

    ``stop_loss`` with ``ambiguous=True`` is the conservative *stop-first* resolution
    of a candle that touched both stop and target (see :class:`AmbiguityPolicy`).
    ``signal_exit``/``order_not_filled``/``order_timeout`` are supported values for
    fill models that use them (the baseline market-order model does not emit the
    last two — documented as planned for limit/timeout handling).
    """

    stop_loss = "stop_loss"
    take_profit = "take_profit"
    time_exit = "time_exit"
    signal_exit = "signal_exit"
    end_of_data = "end_of_data"
    order_not_filled = "order_not_filled"
    order_timeout = "order_timeout"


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
    net_pnl: Decimal  # after fees + slippage + spread + funding
    initial_risk: Decimal  # planned $ risk at stop
    r_multiple: Decimal | None  # net_pnl / initial_risk; None if risk-at-stop invalid
    planned_rr: Decimal
    realized_rr: Decimal
    bars_held: int
    exit_reason: ExitReason
    ambiguous: bool
    rationale: str = ""
    # --- Phase 10 additions (defaults keep older constructors working) -------
    funding: Decimal = Decimal("0")  # funding estimate (included in net_pnl)
    strategy_name: str = ""
    strategy_version: str = ""
    config_version: str = ""
    regime: str | None = None  # populated by regime detection in Phase 11 (placeholder)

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
            "entry_price": decimal_str(self.entry_price),
            "exit_price": decimal_str(self.exit_price),
            "quantity": decimal_str(self.quantity),
            "stop_loss": decimal_str(self.stop_loss),
            "take_profit": decimal_str(self.take_profit),
            "gross_pnl": decimal_str(self.gross_pnl),
            "fees": decimal_str(self.fees),
            "slippage_cost": decimal_str(self.slippage_cost),
            "spread_cost": decimal_str(self.spread_cost),
            "funding": decimal_str(self.funding),
            "net_pnl": decimal_str(self.net_pnl),
            "initial_risk": decimal_str(self.initial_risk),
            "r_multiple": decimal_str(self.r_multiple),
            "planned_rr": decimal_str(self.planned_rr),
            "realized_rr": decimal_str(self.realized_rr),
            "bars_held": self.bars_held,
            "exit_reason": self.exit_reason.value,
            "ambiguous": self.ambiguous,
            "rationale": self.rationale,
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "config_version": self.config_version,
            "regime": self.regime,
        }
