"""Candle-based backtest engine.

Deterministic, single-position, long/short backtester driven by a :class:`Strategy`
and a conservative cost model.

Conservative design choices (no optimistic OHLC assumptions):

* **No lookahead.** A signal computed on the close of bar *i* is executed at the
  **open of bar i+1**.
* **Intrabar ambiguity.** If a candle touches BOTH the stop and the target, the true
  order is unknown, so we assume the **stop** filled first (worst case) and flag the
  trade ``ambiguous``.
* **Adverse costs only.** Fees, half-spread, and slippage always make fills worse.
* **Net results.** Reported P&L is after fees + spread + slippage.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from crypto_trading_bot.analytics.metrics import PerformanceMetrics, compute_metrics
from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.models import (
    AmbiguityPolicy,
    BacktestConfig,
    BacktestTrade,
    ExitReason,
)
from crypto_trading_bot.backtest.versioning import config_version
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy


class BacktestError(ValueError):
    """Raised when input candles are structurally invalid for a backtest."""


@dataclass
class _OpenPosition:
    side: SignalType
    entry_index: int
    entry_time: datetime
    entry_ref: Decimal
    entry_fill: Decimal
    stop: Decimal
    target: Decimal
    quantity: Decimal
    risk_per_unit: Decimal
    rationale: str
    regime: str | None = None  # market regime at the decision bar (Phase 11)


@dataclass(frozen=True)
class BacktestResult:
    strategy_name: str
    symbol: str
    timeframe: str
    candle_count: int
    trades: list[BacktestTrade]
    metrics: PerformanceMetrics
    skipped_signals: int
    warnings: list[str]
    strategy_version: str = ""
    config_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "config_version": self.config_version,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "candle_count": self.candle_count,
            "trade_count": len(self.trades),
            "skipped_signals": self.skipped_signals,
            "warnings": self.warnings,
            "metrics": self.metrics.to_dict(),
            "trades": [t.to_dict() for t in self.trades],
        }


class BacktestEngine:
    def __init__(
        self,
        strategy: Strategy,
        *,
        cost_model: ConservativeCostModel | None = None,
        config: BacktestConfig | None = None,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        self.strategy = strategy
        self.cost_model = cost_model or ConservativeCostModel()
        self.config = config or BacktestConfig()
        # Optional: tag each trade with the market regime at its decision bar.
        self.regime_detector = regime_detector
        self._symbol = ""
        self._timeframe = ""
        self._config_version = ""

    # ----------------------------------------------------------------- public
    def run(self, candles: Sequence[Kline]) -> BacktestResult:
        symbol, timeframe = self._validate(candles)
        self._symbol = symbol
        self._timeframe = timeframe
        self._config_version = config_version(self.strategy, self.cost_model, self.config)

        equity = self.config.starting_equity
        position: _OpenPosition | None = None
        pending: Signal | None = None
        pending_regime: str | None = None
        trades: list[BacktestTrade] = []
        skipped = 0

        # The strategy (and regime detector) only ever read their trailing window, so we
        # pass exactly the last ``eval_window`` candles instead of the whole prefix. This
        # makes the loop O(n * window) instead of O(n^2) — identical signals, far faster.
        eval_window = self.strategy.warmup
        if self.regime_detector is not None:
            eval_window = max(eval_window, self.regime_detector.config.min_bars)

        for i, candle in enumerate(candles):
            # 1) Execute a pending entry at this bar's open (next-bar fill).
            if pending is not None and position is None:
                position = self._open(pending, i, candle, equity, regime=pending_regime)
                if position is None:
                    skipped += 1
                pending = None
                pending_regime = None

            # 2) Manage an open position: check exits on this candle.
            if position is not None:
                resolution = self._resolve_exit(candle, position, i)
                if resolution is not None:
                    exit_ref, reason, ambiguous = resolution
                    trade = self._close(position, i, candle.close_time, exit_ref, reason, ambiguous)
                    equity += trade.net_pnl
                    trades.append(trade)
                    position = None
                # Do not evaluate a new entry on the same candle as an open/exit.
                continue

            # 3) Flat: evaluate the strategy for a possible next-bar entry.
            if pending is None and (i + 1) >= self.strategy.warmup:
                history = candles[max(0, i + 1 - eval_window) : i + 1]
                signal = self.strategy.evaluate(history)
                if signal.is_entry:
                    pending = signal
                    # Classify the regime at the decision bar (no lookahead).
                    if self.regime_detector is not None:
                        pending_regime = self.regime_detector.classify(history).regime.value

        # Close any position still open at the end of the data, conservatively.
        if position is not None:
            last = candles[-1]
            trade = self._close(
                position,
                len(candles) - 1,
                last.close_time,
                last.close,
                ExitReason.end_of_data,
                False,
            )
            trades.append(trade)

        metrics = compute_metrics(trades, starting_equity=self.config.starting_equity)
        return BacktestResult(
            strategy_name=self.strategy.name,
            strategy_version=self.strategy.version,
            config_version=self._config_version,
            symbol=symbol,
            timeframe=timeframe,
            candle_count=len(candles),
            trades=trades,
            metrics=metrics,
            skipped_signals=skipped,
            warnings=[],
        )

    # ---------------------------------------------------------------- helpers
    def _validate(self, candles: Sequence[Kline]) -> tuple[str, str]:
        if not candles:
            return "", ""
        first = candles[0]
        symbol, timeframe, exchange = first.symbol, first.timeframe, first.exchange
        previous_open: datetime | None = None
        for candle in candles:
            if (
                candle.symbol != symbol
                or candle.timeframe != timeframe
                or candle.exchange != exchange
            ):
                raise BacktestError("All candles must share exchange, symbol, and timeframe")
            if previous_open is not None and candle.open_time <= previous_open:
                raise BacktestError("Candles must be strictly increasing by open_time")
            previous_open = candle.open_time
        return symbol, str(timeframe)

    def _open(
        self,
        signal: Signal,
        index: int,
        candle: Kline,
        equity: Decimal,
        *,
        regime: str | None = None,
    ) -> _OpenPosition | None:
        if signal.stop_loss is None or signal.take_profit is None:
            return None
        entry_ref = candle.open
        stop, target = signal.stop_loss, signal.take_profit

        if signal.type == SignalType.long:
            if not (stop < entry_ref < target):
                return None
            risk_per_unit = entry_ref - stop
        else:  # short
            if not (target < entry_ref < stop):
                return None
            risk_per_unit = stop - entry_ref

        if risk_per_unit <= 0:
            return None

        risk_dollars = equity * self.config.risk_per_trade_pct / Decimal("100")
        qty = (risk_dollars / risk_per_unit).quantize(
            self.config.qty_precision, rounding=ROUND_DOWN
        )
        max_qty = (equity * self.config.max_leverage / entry_ref).quantize(
            self.config.qty_precision, rounding=ROUND_DOWN
        )
        if qty > max_qty:
            qty = max_qty
        if qty <= 0:
            return None

        entry_fill = self.cost_model.fill_price(entry_ref, is_buy=signal.type == SignalType.long)
        return _OpenPosition(
            side=signal.type,
            entry_index=index,
            entry_time=candle.open_time,
            entry_ref=entry_ref,
            entry_fill=entry_fill,
            stop=stop,
            target=target,
            quantity=qty,
            risk_per_unit=risk_per_unit,
            rationale=signal.rationale,
            regime=regime,
        )

    def _resolve_exit(
        self, candle: Kline, pos: _OpenPosition, index: int
    ) -> tuple[Decimal, ExitReason, bool] | None:
        if pos.side == SignalType.long:
            hit_stop = candle.low <= pos.stop
            hit_target = candle.high >= pos.target
        else:
            hit_stop = candle.high >= pos.stop
            hit_target = candle.low <= pos.target

        if hit_stop and hit_target:
            # Intrabar order unknown -> conservative: assume stop filled first.
            assert self.config.ambiguity_policy == AmbiguityPolicy.conservative_stop_first
            return pos.stop, ExitReason.stop_loss, True
        if hit_stop:
            return pos.stop, ExitReason.stop_loss, False
        if hit_target:
            return pos.target, ExitReason.take_profit, False

        if (
            self.config.max_holding_bars is not None
            and (index - pos.entry_index) >= self.config.max_holding_bars
        ):
            return candle.close, ExitReason.time_exit, False
        return None

    def _close(
        self,
        pos: _OpenPosition,
        exit_index: int,
        exit_time: datetime,
        exit_ref: Decimal,
        reason: ExitReason,
        ambiguous: bool,
    ) -> BacktestTrade:
        direction = Decimal("1") if pos.side == SignalType.long else Decimal("-1")
        exit_is_buy = pos.side == SignalType.short  # closing a short = buy
        exit_fill = self.cost_model.fill_price(exit_ref, is_buy=exit_is_buy)
        qty = pos.quantity

        raw_pnl = (exit_ref - pos.entry_ref) * qty * direction
        spread_cost = self.cost_model.spread_cost(pos.entry_ref, qty) + self.cost_model.spread_cost(
            exit_ref, qty
        )
        slippage_cost = self.cost_model.slippage_cost(
            pos.entry_ref, qty
        ) + self.cost_model.slippage_cost(exit_ref, qty)
        fees = self.cost_model.fee(pos.entry_ref * qty) + self.cost_model.fee(exit_ref * qty)
        holding_seconds = (exit_time - pos.entry_time).total_seconds()
        funding = self.cost_model.funding_cost(pos.entry_ref * qty, holding_seconds)
        net_pnl = raw_pnl - spread_cost - slippage_cost - fees - funding

        initial_risk = pos.risk_per_unit * qty
        # R = net P&L / initial risk-at-stop; unavailable if risk-at-stop is invalid.
        r_multiple = (net_pnl / initial_risk) if initial_risk > 0 else None
        planned_rr = abs(pos.target - pos.entry_ref) / pos.risk_per_unit
        realized_rr = ((exit_ref - pos.entry_ref) * direction) / pos.risk_per_unit

        return BacktestTrade(
            symbol=self._symbol,
            timeframe=self._timeframe,
            side=pos.side.value,
            entry_time=pos.entry_time,
            exit_time=exit_time,
            entry_price=pos.entry_fill,
            exit_price=exit_fill,
            quantity=qty,
            stop_loss=pos.stop,
            take_profit=pos.target,
            gross_pnl=raw_pnl,
            fees=fees,
            slippage_cost=slippage_cost,
            spread_cost=spread_cost,
            funding=funding,
            net_pnl=net_pnl,
            initial_risk=initial_risk,
            r_multiple=r_multiple,
            planned_rr=planned_rr,
            realized_rr=realized_rr,
            bars_held=exit_index - pos.entry_index,
            exit_reason=reason,
            ambiguous=ambiguous,
            rationale=pos.rationale,
            strategy_name=self.strategy.name,
            strategy_version=self.strategy.version,
            config_version=self._config_version,
            regime=pos.regime,
        )
