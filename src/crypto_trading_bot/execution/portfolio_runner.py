"""Multi-pair paper runner — exercises the breakeven-aware open-risk budget end-to-end.

The single-symbol :class:`TradingRunner` calls the per-trade risk engine directly and holds one
position, so it can never demonstrate the portfolio open-risk budget. This runner drives several
symbols at once through the **centralized** :class:`PortfolioRiskManager`, holding one
:class:`SimulatedBroker` per symbol, and — crucially — it manages **stop-to-breakeven**:

* each step it resolves exits, then moves a winning position's stop to breakeven once it has run
  ``be_trigger_r`` R in its favour (via :func:`apply_breakeven_stop`);
* it then rebuilds :class:`PortfolioState` from every open position's *current* stop using
  :meth:`OpenPositionRisk.from_stop`, so a position trailed to BE reports **zero** remaining
  risk and stops consuming the at-risk slot / risk budget;
* new entries on flat symbols are gated by the portfolio manager against that live state.

So a winner moved to breakeven frees room for another pair to open — the behaviour the
open-risk budget was built for. Paper only: no real orders. Deterministic given its inputs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.backtest.models import BacktestTrade
from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.models import ClosedEconomics, OrderIntent, SimPosition
from crypto_trading_bot.portfolio.risk_manager import (
    OpenPositionRisk,
    PortfolioRiskManager,
    PortfolioState,
)
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.safety.ownership import build_client_order_id
from crypto_trading_bot.strategies.base import Strategy

_ZERO = Decimal("0")

# Called with the fraction (0..1) of bars processed, to drive a live progress bar.
ProgressCallback = Callable[[float], None]
# Called with (closed-trade count, realized P&L) so far, for live partial stats during a run.
StatsCallback = Callable[[int, Decimal], None]


def apply_breakeven_stop(
    position: SimPosition, current_price: Decimal, *, trigger_r: Decimal
) -> bool:
    """Move a winning position's stop to breakeven once it has run ``trigger_r`` R. Returns moved.

    The stop is only ever tightened to the entry (never loosened), and only when unrealized gain
    reaches ``trigger_r * risk_per_unit``. After this the position is *out of risk* — its
    :meth:`OpenPositionRisk.from_stop` contribution becomes zero.
    """
    if position.risk_per_unit <= 0 or trigger_r <= 0:
        return False
    if position.side == PositionSide.long:
        if position.stop >= position.entry_ref:  # already at/above breakeven
            return False
        gain = current_price - position.entry_ref
    else:
        if position.stop <= position.entry_ref:
            return False
        gain = position.entry_ref - current_price
    if gain >= trigger_r * position.risk_per_unit:
        position.stop = position.entry_ref
        return True
    return False


@dataclass
class PortfolioRunResult:
    symbols: list[str]
    bars: int = 0
    opened: int = 0
    closed: int = 0
    breakeven_moves: int = 0
    rejected: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)
    starting_equity: Decimal = Decimal("100")
    ending_equity: Decimal = Decimal("100")
    realized_pnl: Decimal = _ZERO
    # Combined closed trades across all symbols (for the canonical multi-symbol metrics).
    trades: list[BacktestTrade] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbols": self.symbols,
            "bars": self.bars,
            "opened": self.opened,
            "closed": self.closed,
            "breakeven_moves": self.breakeven_moves,
            "rejected": self.rejected,
            "rejections_by_reason": dict(self.rejections_by_reason),
            "starting_equity": str(self.starting_equity),
            "ending_equity": str(self.ending_equity),
            "realized_pnl": str(self.realized_pnl),
        }


class PortfolioPaperRunner:
    """Drive aligned multi-symbol candle streams through the portfolio risk manager. Paper only."""

    def __init__(
        self,
        *,
        manager: PortfolioRiskManager,
        strategies: dict[str, Strategy],
        trading_mode: TradingMode,
        starting_equity: Decimal = Decimal("100"),
        be_trigger_r: Decimal = Decimal("1.0"),
        market: MarketConditions | None = None,
        max_holding_bars: int | None = None,
    ) -> None:
        self.manager = manager
        self.strategies = strategies
        self.trading_mode = trading_mode
        self.starting_equity = starting_equity
        self.be_trigger_r = be_trigger_r
        self.market = market or MarketConditions()
        self.brokers: dict[str, SimulatedBroker] = {
            symbol: SimulatedBroker(max_holding_bars=max_holding_bars) for symbol in strategies
        }
        self._equity = starting_equity

    def run(
        self,
        candles_by_symbol: dict[str, list[Kline]],
        *,
        progress_cb: ProgressCallback | None = None,
        stats_cb: StatsCallback | None = None,
    ) -> PortfolioRunResult:
        symbols = list(candles_by_symbol)
        n = min(len(candles_by_symbol[s]) for s in symbols)
        result = PortfolioRunResult(
            symbols=symbols,
            starting_equity=self.starting_equity,
            ending_equity=self.starting_equity,
        )
        # Report progress at ~1% granularity (cheap; the callback throttles DB writes itself).
        step = max(1, n // 100)

        for i in range(n):
            if i % step == 0:
                if progress_cb is not None:
                    progress_cb(i / n)
                if stats_cb is not None:  # live partial stats (closed trades so far + realized)
                    stats_cb(len(result.trades), result.realized_pnl)
            # A) resolve exits, then move winners to breakeven.
            for symbol in symbols:
                broker = self.brokers[symbol]
                candle = candles_by_symbol[symbol][i]
                if broker.has_position():
                    resolution = broker.resolve_exit(candle, i)
                    if resolution is not None:
                        pos = broker.position
                        closed = broker.close_position(resolution, bar_index=i)
                        self._equity += closed.net_pnl
                        result.realized_pnl += closed.net_pnl
                        result.closed += 1
                        if pos is not None:
                            result.trades.append(self._to_trade(symbol, pos, closed, candle))
                if (
                    broker.has_position()
                    and broker.position is not None
                    and apply_breakeven_stop(
                        broker.position, candle.close, trigger_r=self.be_trigger_r
                    )
                ):
                    result.breakeven_moves += 1

            # B) entries for flat symbols, gated by the portfolio open-risk budget.
            for symbol in symbols:
                broker = self.brokers[symbol]
                if broker.has_position():
                    continue
                candle = candles_by_symbol[symbol][i]
                strat = self.strategies[symbol]
                if (i + 1) < strat.warmup:
                    continue
                signal = strat.evaluate(candles_by_symbol[symbol][: i + 1])
                if not signal.is_entry or signal.stop_loss is None:
                    continue
                proposal = TradeProposal.from_signal(
                    signal,
                    symbol=symbol,
                    entry_price=candle.close,
                    strategy_name=strat.name,
                )
                decision = self.manager.evaluate(
                    proposal,
                    account=self._account_state(),
                    trading_mode=self.trading_mode,
                    market=self.market,
                    portfolio=self._portfolio_state(),
                )
                if decision.approved and decision.decision.approved_quantity is not None:
                    intent = self._intent(
                        symbol, signal, candle, decision.decision.approved_quantity, i
                    )
                    broker.open_position(intent, bar_index=i, when=candle.open_time)
                    result.opened += 1
                else:
                    result.rejected += 1
                    reason = (
                        decision.decision.reason.value if decision.decision.reason else "unknown"
                    )
                    result.rejections_by_reason[reason] = (
                        result.rejections_by_reason.get(reason, 0) + 1
                    )

        result.bars = n
        result.ending_equity = self._equity
        return result

    # -------------------------------------------------------------- helpers
    def _portfolio_state(self) -> PortfolioState:
        """Build the live portfolio state from each open position's *current* stop (BE-aware)."""
        positions: list[OpenPositionRisk] = []
        for symbol, broker in self.brokers.items():
            pos = broker.position
            if pos is None:
                continue
            group = "crypto_major"
            sc = self.manager.symbols.get(symbol)
            if sc is not None:
                group = sc.correlation_group
            positions.append(
                OpenPositionRisk.from_stop(
                    symbol,
                    pos.side,
                    entry=pos.entry_ref,
                    stop=pos.stop,
                    quantity=pos.quantity,
                    correlation_group=group,
                )
            )
        return PortfolioState(open_positions=tuple(positions))

    def _account_state(self) -> AccountState:
        # Counts/risk are enforced via PortfolioState; the engine's own count check is left at 0.
        return AccountState(equity=self._equity, available_balance=self._equity)

    @staticmethod
    def _to_trade(
        symbol: str, pos: SimPosition, closed: ClosedEconomics, candle: Kline
    ) -> BacktestTrade:
        """Build a full :class:`BacktestTrade` from a closed position (for combined metrics)."""
        return BacktestTrade(
            symbol=symbol,
            timeframe=str(candle.timeframe),
            side=pos.side.value,
            entry_time=pos.entry_time,
            exit_time=candle.open_time,
            entry_price=closed.entry_fill,
            exit_price=closed.exit_fill,
            quantity=closed.quantity,
            stop_loss=pos.stop,
            take_profit=pos.target if pos.target is not None else pos.entry_ref,
            gross_pnl=closed.gross_pnl,
            fees=closed.fees,
            slippage_cost=closed.slippage_cost,
            spread_cost=closed.spread_cost,
            net_pnl=closed.net_pnl,
            initial_risk=closed.initial_risk,
            r_multiple=closed.r_multiple,
            planned_rr=closed.planned_rr,
            realized_rr=closed.realized_rr,
            bars_held=closed.bars_held,
            exit_reason=closed.exit_reason,
            ambiguous=closed.ambiguous,
            strategy_name=pos.strategy_name or "",
        )

    def _intent(
        self, symbol: str, signal: Any, candle: Kline, quantity: Decimal, index: int
    ) -> OrderIntent:
        return OrderIntent(
            client_order_id=build_client_order_id("CBOT_OPUS", f"{symbol}-{index}"),
            symbol=symbol,
            side=PositionSide(signal.type.value),
            order_type="market",
            quantity=quantity,
            reference_price=candle.close,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            strategy_name=self.strategies[symbol].name,
            rationale=signal.rationale,
        )
