"""Multi-symbol paper runner - timestamp-aligned, no-lookahead, ranked-candidate allocation.

This runner drives a *basket* of symbols through the **signal → scoring → portfolio risk →
executor** path, holding one :class:`SimulatedBroker` per symbol and the centralized
:class:`PortfolioRiskManager`. Three correctness properties define it (CLAUDE.md §8, §11):

1. **No same-bar entry.** A signal computed from a *closed* candle at time ``t`` is stored as a
   pending order and filled no earlier than that symbol's **next** candle open. A candidate can
   never be both generated and filled on the same bar (the old runner entered at the signal bar's
   close - optimistic lookahead).
2. **Timestamp-aligned replay.** Symbols are replayed by event time via
   :class:`~crypto_trading_bot.backtest.timestamp_replay.TimestampReplay`, not by array index, so
   symbols with different launch dates or gaps are never silently misaligned, and a symbol is
   inactive until it is past warmup.
3. **Ranked allocation, not first-valid.** Each decision cycle, candidates from *all* flat active
   symbols are collected, hard-gated, scored (:mod:`crypto_trading_bot.scoring`) and ranked; only
   the top ``max_new_positions_per_decision_cycle`` are submitted (a rolling 15-minute cap also
   applies). The portfolio risk manager keeps final authority at fill time.

It also manages stop-to-breakeven so a winner trailed to BE reports zero remaining risk and frees
the at-risk budget for another pair. Paper only: no real orders. Deterministic given its inputs.

Threshold gating (``rules_score >= 0.62`` / ``final_score >= 0.66``) is **off by default here**
because the cross-sectional feature pipeline that produces real component scores is built in a later
phase; until then the ranking + per-cycle cap are the active behaviour change, and the standalone
allocator in :mod:`crypto_trading_bot.signals.candidates` is what enforces the full thresholds (and
is unit-tested as such). Turn it on via ``enforce_score_thresholds=True``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from crypto_trading_bot.alpha.base import AlphaContext, AlphaModule, AlphaResult, evaluate_setup
from crypto_trading_bot.alpha.generator import GenerationInputs, generate
from crypto_trading_bot.backtest.models import BacktestTrade, ExitReason
from crypto_trading_bot.backtest.timestamp_replay import TimestampReplay
from crypto_trading_bot.data.timeframes import SymbolTimeframes, build_timeframes
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.domain.market_data import Kline, Timeframe
from crypto_trading_bot.execution.broker import SimulatedBroker
from crypto_trading_bot.execution.candidate_recorder import CandidateSink
from crypto_trading_bot.execution.models import ClosedEconomics, OrderIntent, SimPosition
from crypto_trading_bot.features.cross_sectional import (
    DEFAULT_MARKET_SYMBOLS,
    UniverseScores,
    compute_universe_scores,
    last_bar_return,
    to_components,
)
from crypto_trading_bot.ml.candidate_dataset import CandidateOutcome
from crypto_trading_bot.portfolio.risk_manager import (
    OpenPositionRisk,
    PortfolioRiskManager,
    PortfolioState,
)
from crypto_trading_bot.regime.router_v2 import (
    ProductionRegime,
    RegimeDecision,
    RegimeRouterV2,
    htf_directional_bias,
)
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.safety.ownership import build_client_order_id
from crypto_trading_bot.scoring.hybrid_score import MLScores
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    SelectionStatus,
    rank_and_select,
)
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

_ZERO = Decimal("0")
_HALF = Decimal("0.5")
_ONE = Decimal("1")
_THREE = Decimal("3")

# Called with the fraction (0..1) of bars processed, to drive a live progress bar.
ProgressCallback = Callable[[float], None]
# Called with (closed-trade count, realized P&L) so far, for live partial stats during a run.
StatsCallback = Callable[[int, Decimal], None]


class MLScorer:
    """Advisory ML scorer: maps a candidate to :class:`MLScores`, or ``None`` (no opinion).

    This is the injection point that removes the old ``ml_available=False`` hardcode (P2J). When a
    scorer is provided the runner uses ML in ranking; with no scorer ranking is rules-only. ML is
    never able to lift a candidate whose ``rules_score`` is below the gate - that invariant lives in
    :func:`~crypto_trading_bot.scoring.hybrid_score.hybrid_score`, not here.
    """

    def score(self, candidate: CandidateSignal) -> MLScores | None:  # pragma: no cover - protocol
        raise NotImplementedError


def apply_breakeven_stop(
    position: SimPosition, current_price: Decimal, *, trigger_r: Decimal
) -> bool:
    """Move a winning position's stop to breakeven once it has run ``trigger_r`` R. Returns moved.

    The stop is only ever tightened to the entry (never loosened), and only when unrealized gain
    reaches ``trigger_r * risk_per_unit``. After this the position is *out of risk* - its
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


_RULES_GATE = Decimal("0.62")
_FINAL_GATE = Decimal("0.66")


@dataclass
class _PendingEntry:
    """A selected candidate waiting to fill at the symbol's next candle open (next-bar timing)."""

    symbol: str
    signal: Signal
    decision_time: datetime
    candidate_id: str
    strategy_module: str = ""


def _count_direction(result: PortfolioRunResult, candidate: CandidateSignal) -> None:
    if candidate.direction == SignalType.long:
        result.candidates_long += 1
    elif candidate.direction == SignalType.short:
        result.candidates_short += 1
    m = candidate.strategy_module
    result.candidates_by_module[m] = result.candidates_by_module.get(m, 0) + 1


@dataclass
class PortfolioRunResult:
    symbols: list[str]
    bars: int = 0
    opened: int = 0
    closed: int = 0
    breakeven_moves: int = 0
    rejected: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)
    candidates_generated: int = 0
    candidates_hard_rejected: int = 0
    # P2J explicit gating stages (diagnostic; counted even when thresholds are not enforced).
    candidates_rules_passed: int = 0
    candidates_final_passed: int = 0
    candidates_selected: int = 0
    candidates_executed: int = 0
    candidates_long: int = 0
    candidates_short: int = 0
    candidates_by_module: dict[str, int] = field(default_factory=dict)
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
            "candidates_generated": self.candidates_generated,
            "candidates_hard_rejected": self.candidates_hard_rejected,
            "candidates_rules_passed": self.candidates_rules_passed,
            "candidates_final_passed": self.candidates_final_passed,
            "candidates_selected": self.candidates_selected,
            "candidates_executed": self.candidates_executed,
            "candidates_long": self.candidates_long,
            "candidates_short": self.candidates_short,
            "candidates_by_module": dict(self.candidates_by_module),
            "starting_equity": str(self.starting_equity),
            "ending_equity": str(self.ending_equity),
            "realized_pnl": str(self.realized_pnl),
        }


class PortfolioPaperRunner:
    """Timestamp-aligned, no-lookahead, ranked multi-symbol paper runner. Paper only."""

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
        max_new_positions_per_decision_cycle: int = 1,
        max_new_positions_per_15m: int = 2,
        enforce_score_thresholds: bool = False,
        candidate_sink: CandidateSink | None = None,
        market_context_symbols: Sequence[str] = DEFAULT_MARKET_SYMBOLS,
        regime_router: RegimeRouterV2 | None = None,
        alpha_modules: Sequence[AlphaModule] | None = None,
        allow_single_stream_timeframe_proxy: bool = False,
        ml_scorer: MLScorer | None = None,
        generate_from_alpha: bool | None = None,
    ) -> None:
        self.manager = manager
        self.strategies = strategies
        self.trading_mode = trading_mode
        self.starting_equity = starting_equity
        self.be_trigger_r = be_trigger_r
        self.market = market or MarketConditions()
        self.max_per_cycle = max_new_positions_per_decision_cycle
        self.max_per_15m = max_new_positions_per_15m
        self.enforce_score_thresholds = enforce_score_thresholds
        self.candidate_sink = candidate_sink
        self.market_context_symbols = tuple(market_context_symbols)
        self.regime_router = regime_router
        self.alpha_modules = tuple(alpha_modules) if alpha_modules is not None else None
        self.allow_single_stream_timeframe_proxy = allow_single_stream_timeframe_proxy
        self.ml_scorer = ml_scorer
        # Canonical (P2J): alpha modules GENERATE candidates (real long/short geometry + module
        # name). Defaults on whenever alpha modules + a regime router are present; legacy
        # strategy.evaluate generation is used otherwise (and kept for back-compat tests).
        self.generate_from_alpha = (
            generate_from_alpha
            if generate_from_alpha is not None
            else (self.alpha_modules is not None and regime_router is not None)
        )
        self.brokers: dict[str, SimulatedBroker] = {
            symbol: SimulatedBroker(max_holding_bars=max_holding_bars) for symbol in strategies
        }
        self._equity = starting_equity
        # Per open position: candidate_id, running [MFE_R, MAE_R], and (entry_ref, risk/unit, long).
        self._open_candidate: dict[str, str] = {}
        self._excursion: dict[str, list[Decimal]] = {}
        self._entry_geom: dict[str, tuple[Decimal, Decimal, bool]] = {}
        # True multi-timeframe frames per symbol (set by run_multi_timeframe); None = single stream.
        self._frames: dict[str, SymbolTimeframes] | None = None

    def run_multi_timeframe(
        self,
        candles_1m_by_symbol: Mapping[str, Sequence[Kline]],
        *,
        progress_cb: ProgressCallback | None = None,
        stats_cb: StatsCallback | None = None,
    ) -> PortfolioRunResult:
        """Run from **1m base candles**, building true 5m/15m/1h/4h streams (CLAUDE.md §6-§7, P1C).

        The decision loop runs on the resampled 5m stream (next-bar fills on 5m); the regime router
        gets true closed 15m/1h, the alpha modules the 5m setup stream, and cross-sectional ranks
        the true closed 1h/4h returns. This is the no-proxy path.
        """
        self._frames = build_timeframes(candles_1m_by_symbol)
        decision = {s: list(f.decision_5m) for s, f in self._frames.items()}
        try:
            return self._run(decision, progress_cb=progress_cb, stats_cb=stats_cb)
        finally:
            self._frames = None

    def run(
        self,
        candles_by_symbol: dict[str, list[Kline]],
        *,
        progress_cb: ProgressCallback | None = None,
        stats_cb: StatsCallback | None = None,
    ) -> PortfolioRunResult:
        # A regime router needs true multi-timeframe input; refuse to silently proxy a single stream
        # as both 15m and 1h unless the caller explicitly opts in (CLAUDE.md §5, P1C).
        if (
            self.regime_router is not None
            and not self.allow_single_stream_timeframe_proxy
        ):
            raise ValueError(
                "regime_router requires multi-timeframe input: call run_multi_timeframe() with 1m "
                "candles, or set allow_single_stream_timeframe_proxy=True to use the legacy proxy."
            )
        self._frames = None
        return self._run(candles_by_symbol, progress_cb=progress_cb, stats_cb=stats_cb)

    def _run(
        self,
        candles_by_symbol: dict[str, list[Kline]],
        *,
        progress_cb: ProgressCallback | None = None,
        stats_cb: StatsCallback | None = None,
    ) -> PortfolioRunResult:
        symbols = list(candles_by_symbol)
        warmup = {s: max(1, self.strategies[s].warmup) for s in symbols}
        replay = TimestampReplay(candles_by_symbol, warmup_bars=warmup)
        timeline = replay.timeline()
        n = len(timeline)
        result = PortfolioRunResult(
            symbols=symbols,
            starting_equity=self.starting_equity,
            ending_equity=self.starting_equity,
        )
        step_every = max(1, n // 100)
        pending: dict[str, _PendingEntry] = {}
        # Decision timestamps that produced a pending entry, for the rolling 15-minute cap.
        recent_entry_times: deque[datetime] = deque()
        self._open_candidate.clear()
        self._excursion.clear()
        self._entry_geom.clear()
        # Regime is evaluated per closed 15m bar; cache the last decision + its 15m close per symbol
        # so the router advances once per 15m (preserving its hysteresis/dwell semantics).
        self._last_regime: dict[str, RegimeDecision] = {}
        self._last_regime_close: dict[str, datetime] = {}
        tf = _infer_timeframe(candles_by_symbol)

        for idx, t in enumerate(timeline):
            if idx % step_every == 0:
                if progress_cb is not None:
                    progress_cb(idx / n)
                if stats_cb is not None:
                    stats_cb(len(result.trades), result.realized_pnl)

            touched: set[str] = set()  # symbols opened/closed this timestamp → skip new signals

            # A) Fill pending entries at this candle's open (next-bar), gated by portfolio risk.
            for symbol in symbols:
                entry = pending.get(symbol)
                if entry is None:
                    continue
                candle = replay.candle_at(symbol, t)
                if candle is None or candle.open_time <= entry.decision_time:
                    continue  # not yet at/after the decision symbol's next candle
                del pending[symbol]
                if self.brokers[symbol].has_position():
                    continue
                if self._try_open(
                    symbol, entry.signal, candle, result, entry.candidate_id,
                    entry.strategy_module,
                ):
                    touched.add(symbol)

            # B) Resolve exits on this candle, then C) move winners to breakeven.
            for symbol in symbols:
                broker = self.brokers[symbol]
                candle = replay.candle_at(symbol, t)
                if candle is None or not broker.has_position():
                    continue
                self._update_excursion(symbol, candle)  # track MFE/MAE while held (incl. exit bar)
                resolution = broker.resolve_exit(candle, idx)
                if resolution is not None:
                    pos = broker.position
                    closed = broker.close_position(resolution, bar_index=idx)
                    self._equity += closed.net_pnl
                    result.realized_pnl += closed.net_pnl
                    result.closed += 1
                    touched.add(symbol)
                    if pos is not None:
                        result.trades.append(self._to_trade(symbol, pos, closed, candle))
                    self._emit_outcome(symbol, closed)
                elif apply_breakeven_stop(
                    broker.position, candle.close, trigger_r=self.be_trigger_r  # type: ignore[arg-type]
                ):
                    result.breakeven_moves += 1

            # D) Collect candidates from flat active symbols, rank, and queue the top one(s).
            self._collect_and_queue(
                replay, t, tf, touched, pending, recent_entry_times, result
            )

        result.bars = n
        result.ending_equity = self._equity
        return result

    # ------------------------------------------------------- candidate cycle
    def _collect_and_queue(
        self,
        replay: TimestampReplay,
        t: datetime,
        tf: Timeframe,
        touched: set[str],
        pending: dict[str, _PendingEntry],
        recent_entry_times: deque[datetime],
        result: PortfolioRunResult,
    ) -> None:
        # Cross-sectional scores are computed over the WHOLE active universe (not only the symbols
        # with a signal), so relative strength / volume / liquidity ranks are true cross-sections.
        active_windows = {
            s: replay.history_until(s, t) for s in replay.symbols if replay.is_active(s, t)
        }
        # In multi-timeframe mode, relative-strength ranks use the TRUE closed 1h / 4h returns.
        returns_1h, returns_4h = self._context_returns(replay, t, active_windows)
        universe = compute_universe_scores(
            active_windows, timeframe=tf, returns_1h=returns_1h, returns_4h=returns_4h
        )
        # Advance the regime router for EVERY active symbol (state continuity), even those holding a
        # position. In multi-timeframe mode it consumes the true 15m / 1h streams and only re-runs
        # when a new 15m bar has closed.
        regimes: dict[str, RegimeDecision] = {}
        if self.regime_router is not None:
            for symbol in sorted(active_windows):
                regimes[symbol] = self._regime_decision(replay, symbol, t, active_windows[symbol])

        candidates: list[CandidateSignal] = []
        signal_by_id: dict[str, tuple[str, Signal, str]] = {}
        for symbol in replay.symbols:
            if symbol in touched or symbol in pending:
                continue
            if self.brokers[symbol].has_position() or not replay.is_active(symbol, t):
                continue
            history = replay.history_until(symbol, t)
            warmup_ok = self._warmup_ok(replay, symbol, t)
            htf_dir = self._symbol_htf_dir(replay, symbol, t)
            for candidate, signal, block_reason in self._symbol_candidates(
                symbol, history, universe.get(symbol), htf_dir, regimes.get(symbol), warmup_ok
            ):
                result.candidates_generated += 1
                _count_direction(result, candidate)
                # Regime no-trade / transition / setup rejections never reach ranking; recorded for
                # diagnostics and blocked here with their precise reason (gates beat scoring).
                if block_reason is not None:
                    candidate.selection_status = SelectionStatus.rejected_hard_gate.value
                    candidate.hard_rejection_reason = block_reason
                    if self.candidate_sink is not None:
                        self.candidate_sink.record(candidate)
                    result.candidates_hard_rejected += 1
                    continue
                candidates.append(candidate)
                signal_by_id[candidate.candidate_id] = (symbol, signal, candidate.strategy_module)

        if not candidates:
            return

        # ML is advisory and injectable (P2J): populate each candidate's MLScores before ranking
        # when a scorer is provided, else ranking is rules-only. No ml_available hardcode.
        if self.ml_scorer is not None:
            for candidate in candidates:
                candidate.ml = self.ml_scorer.score(candidate)

        # Rolling 15-minute cap: how many more new entries may be initiated at this decision time.
        cutoff = t - timedelta(minutes=15)
        while recent_entry_times and recent_entry_times[0] < cutoff:
            recent_entry_times.popleft()
        slots_15m = max(0, self.max_per_15m - len(recent_entry_times))
        max_new = min(self.max_per_cycle, slots_15m)

        selection = rank_and_select(
            candidates,
            max_new=max_new,
            ml_available=self.ml_scorer is not None,
            enforce_thresholds=self.enforce_score_thresholds,
        )
        result.candidates_hard_rejected += sum(
            1 for c in selection.rejected if c.hard_rejection_reason is not None
        )
        # Explicit gating-stage diagnostics: how many would pass rules / final thresholds (computed
        # for every scored candidate, independent of whether thresholds are enforced).
        for candidate in candidates:
            if candidate.rules_score is not None and candidate.rules_score >= _RULES_GATE:
                result.candidates_rules_passed += 1
            if candidate.final_score is not None and candidate.final_score >= _FINAL_GATE:
                result.candidates_final_passed += 1
        result.candidates_selected += len(selection.selected)
        # Persist EVERY generated candidate (selected, rejected, skipped) at decision time.
        if self.candidate_sink is not None:
            for candidate in (*selection.selected, *selection.rejected, *selection.skipped):
                self.candidate_sink.record(candidate)
        for candidate in selection.selected:
            symbol, signal, module = signal_by_id[candidate.candidate_id]
            pending[symbol] = _PendingEntry(
                symbol=symbol, signal=signal, decision_time=t,
                candidate_id=candidate.candidate_id, strategy_module=module,
            )
            recent_entry_times.append(t)

    # ------------------------------------------------- multi-timeframe helpers
    def _cutoff(self, replay: TimestampReplay, symbol: str, t: datetime) -> datetime:
        """The decision candle's close at ``t`` (higher-timeframe candles must close by then)."""
        candle = replay.candle_at(symbol, t)
        return candle.close_time if candle is not None else t

    def _context_returns(
        self, replay: TimestampReplay, t: datetime, active_windows: Mapping[str, Sequence[Kline]]
    ) -> tuple[dict[str, Decimal] | None, dict[str, Decimal] | None]:
        """True closed 1h / 4h relative-strength returns per symbol (multi-timeframe mode only)."""
        if self._frames is None:
            return None, None
        returns_1h: dict[str, Decimal] = {}
        returns_4h: dict[str, Decimal] = {}
        for symbol in active_windows:
            frames = self._frames.get(symbol)
            if frames is None:
                continue
            cut = self._cutoff(replay, symbol, t)
            r1 = last_bar_return(frames.context_1h_until(cut))
            if r1 is not None:
                returns_1h[symbol] = r1
            r4 = last_bar_return(frames.context_4h_until(cut))
            if r4 is not None:
                returns_4h[symbol] = r4
        return returns_1h, returns_4h

    def _symbol_htf_dir(
        self, replay: TimestampReplay, symbol: str, t: datetime
    ) -> Decimal | None:
        """The SYMBOL's OWN higher-timeframe (15m+1h) trend in [-1, +1], from the regime detector.

        The single directional source - the directional gate and the market_alignment score both
        read it. Per-symbol (no coin tracks BTC/ETH closely enough to gate on a market backdrop).
        """
        if self._frames is None:  # single-stream proxy: 15m == 1h == the decision stream
            c15 = c1h = replay.history_until(symbol, t)
        else:
            frames = self._frames.get(symbol)
            if frames is None:
                return None
            cut = self._cutoff(replay, symbol, t)
            c15, c1h = frames.regime_15m_until(cut), frames.context_1h_until(cut)
        if not c15 or not c1h:
            return None
        return Decimal(str(htf_directional_bias(c15, c1h)))

    def _regime_decision(
        self, replay: TimestampReplay, symbol: str, t: datetime, decision_history: Sequence[Kline]
    ) -> RegimeDecision:
        """Get the symbol's regime, re-running the router only when a new 15m bar has closed."""
        assert self.regime_router is not None
        if self._frames is None:  # single-stream proxy: 15m == 1h == the decision stream
            return self.regime_router.update(symbol, t, decision_history, decision_history)
        frames = self._frames[symbol]
        cut = self._cutoff(replay, symbol, t)
        c15 = frames.regime_15m_until(cut)
        latest_15m_close = c15[-1].close_time if c15 else None
        last = self._last_regime.get(symbol)
        if (
            last is not None
            and latest_15m_close is not None
            and self._last_regime_close.get(symbol) == latest_15m_close
        ):
            return last  # no new 15m bar since the last evaluation -> reuse it
        decision = self.regime_router.update(symbol, t, c15, frames.context_1h_until(cut))
        self._last_regime[symbol] = decision
        if latest_15m_close is not None:
            self._last_regime_close[symbol] = latest_15m_close
        return decision

    def _warmup_ok(self, replay: TimestampReplay, symbol: str, t: datetime) -> bool:
        """Whether the symbol has enough multi-timeframe warmup for the regime/feature pipeline.

        Only enforced in multi-timeframe mode *with* a regime router (the warmup minimums exist to
        feed the regime/cross-sectional layer). Without a router, the strategy's own warmup governs.
        """
        if self._frames is None or self.regime_router is None:
            return True
        frames = self._frames.get(symbol)
        return frames is not None and frames.has_warmup(self._cutoff(replay, symbol, t))

    def _symbol_candidates(
        self,
        symbol: str,
        history: Sequence[Kline],
        scores: UniverseScores | None,
        bias: Decimal | None,
        regime: RegimeDecision | None,
        warmup_ok: bool,
    ) -> list[tuple[CandidateSignal, Signal, str | None]]:
        """All candidates for one symbol this cycle: alpha-generated (P2J) or legacy strategy.

        Canonical path: the alpha modules *generate* real long/short setups (geometry + module
        name). Legacy path (no router / opt-out): the symbol's strategy emits one signal that the
        alpha modules then score. Returns ``(candidate, execution_signal, block_reason)`` tuples;
        a non-null block reason means the candidate is recorded but must not reach ranking.
        """
        if not self.generate_from_alpha or self.alpha_modules is None:
            strat = self.strategies[symbol]
            signal = strat.evaluate(history)
            if not signal.is_entry or signal.stop_loss is None:
                return []
            candidate, block = self._evaluate_candidate(
                symbol, signal, history, strat, scores, bias, regime, warmup_ok
            )
            return [(candidate, signal, block)]

        if not warmup_ok or regime is None:
            return []
        us = scores if scores is not None else UniverseScores(symbol=symbol)
        gi = GenerationInputs(
            symbol=symbol,
            active_regime=regime.active_regime,
            regime_confidence=regime.regime_confidence,
            blocks_entry=regime.blocks_entry,
            candles=history,
            rs_rank_1h=us.return_rank_1h,
            rs_rank_4h=us.return_rank_4h,
            volume_rank=us.volume_rank,
            htf_trend_dir=bias,
        )
        out: list[tuple[CandidateSignal, Signal, str | None]] = []
        for r in generate(self.alpha_modules, gi):
            signal = Signal(r.direction, stop_loss=r.stop_planned, take_profit=r.tp_planned)
            candidate = self._candidate_from_alpha(symbol, r, history, us, bias, regime)
            block = None if r.hard_gate_passed else (r.rejection_reason or "setup_rejected")
            out.append((candidate, signal, block))
        return out

    def _candidate_from_alpha(
        self,
        symbol: str,
        r: AlphaResult,
        history: Sequence[Kline],
        us: UniverseScores,
        bias: Decimal | None,
        regime: RegimeDecision,
    ) -> CandidateSignal:
        """Build a decision-time candidate from a generated alpha setup (real geometry + module)."""
        entry = r.entry_planned
        rr_score = _clamp01((r.rr_planned - _ONE) / _THREE)
        components = to_components(
            us,
            r.direction,
            rr_score=rr_score,
            market_bias_value=bias,
            regime_confidence=regime.regime_confidence,
            setup_quality=r.setup_quality,
        )
        risk_pct = abs(entry - r.stop_planned) / entry if entry > 0 else None
        snapshot: dict[str, float | None] = {
            "relative_strength": float(components.relative_strength),
            "liquidity": float(components.liquidity),
            "volatility": float(components.volatility),
            "market_alignment": float(components.market_alignment),
            "rr": float(components.rr),
            "setup_quality": float(r.setup_quality),
            "trigger_quality": float(r.trigger_quality),
            "market_bias": None if bias is None else float(bias),
        }
        return CandidateSignal(
            candidate_id=new_id(),
            timestamp=history[-1].open_time,
            symbol=symbol,
            strategy_module=r.strategy_module,
            direction=r.direction,
            entry_reference_price=entry,
            stop_loss=r.stop_planned,
            take_profit=r.tp_planned,
            planned_rr=r.rr_planned,
            risk_distance_pct=risk_pct,
            active_regime=regime.active_regime.value,
            regime_confidence=regime.regime_confidence,
            regime_scores=_regime_scores_dict(regime),
            is_transitioning=regime.transition_state,
            components=components,
            feature_snapshot=snapshot,
            relative_strength_rank_1h=us.rs_rank_pos_1h,
            relative_strength_rank_4h=us.rs_rank_pos_4h,
            volume_rank=us.volume_rank_pos,
            liquidity_rank=us.liquidity_rank_pos,
            volatility_percentile=us.volatility_score,
            exit_policy=r.exit_policy,  # the strategy's own trade management
        )

    def _evaluate_candidate(
        self,
        symbol: str,
        signal: Signal,
        history: Sequence[Kline],
        strat: Strategy,
        scores: UniverseScores | None,
        bias: Decimal | None,
        regime: RegimeDecision | None,
        warmup_ok: bool,
    ) -> tuple[CandidateSignal, str | None]:
        """Build a decision-time candidate with real regime + setup components, plus a block reason.

        ``regime_confidence`` comes from the regime router; ``setup_quality`` from the matching
        alpha module. Insufficient multi-timeframe warmup, a no-trade / transition regime, or a
        failed/absent setup returns a non-null block reason - the candidate is still built (for
        diagnostics) but must not reach ranking. With no router/alpha modules, both stay neutral.
        """
        candle = history[-1]
        entry = candle.close
        planned_rr = _planned_rr(signal, entry)
        rr_score = _clamp01((planned_rr - _ONE) / _THREE) if planned_rr is not None else _HALF
        us = scores if scores is not None else UniverseScores(symbol=symbol)

        regime_conf = regime.regime_confidence if regime is not None else _HALF
        if not warmup_ok:
            block_reason: str | None = "insufficient_history"
            setup_quality, trigger_quality = _ZERO, None
        else:
            block_reason, setup_quality, trigger_quality = self._setup_quality(
                symbol, signal, history, us, regime, planned_rr, bias
            )

        components = to_components(
            us,
            signal.type,
            rr_score=rr_score,
            market_bias_value=bias,
            regime_confidence=regime_conf,
            setup_quality=setup_quality,
        )
        risk_pct = abs(entry - signal.stop_loss) / entry if signal.stop_loss and entry > 0 else None
        snapshot: dict[str, float | None] = dict(signal.features)
        snapshot.update(
            relative_strength=float(components.relative_strength),
            liquidity=float(components.liquidity),
            volatility=float(components.volatility),
            market_alignment=float(components.market_alignment),
            rr=float(components.rr),
            setup_quality=float(setup_quality),
            trigger_quality=None if trigger_quality is None else float(trigger_quality),
            market_bias=None if bias is None else float(bias),
        )
        candidate = CandidateSignal(
            candidate_id=new_id(),
            timestamp=candle.open_time,
            symbol=symbol,
            strategy_module=strat.name,
            direction=signal.type,
            entry_reference_price=entry,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            planned_rr=planned_rr,
            risk_distance_pct=risk_pct,
            active_regime=regime.active_regime.value if regime is not None else signal.regime,
            regime_confidence=regime.regime_confidence if regime is not None else None,
            regime_scores=_regime_scores_dict(regime),
            is_transitioning=regime.transition_state if regime is not None else False,
            components=components,
            feature_snapshot=snapshot,
            relative_strength_rank_1h=us.rs_rank_pos_1h,
            relative_strength_rank_4h=us.rs_rank_pos_4h,
            volume_rank=us.volume_rank_pos,
            liquidity_rank=us.liquidity_rank_pos,
            volatility_percentile=us.volatility_score,
        )
        return candidate, block_reason

    def _setup_quality(
        self,
        symbol: str,
        signal: Signal,
        history: Sequence[Kline],
        us: UniverseScores,
        regime: RegimeDecision | None,
        planned_rr: Decimal | None,
        bias: Decimal | None = None,
    ) -> tuple[str | None, Decimal, Decimal | None]:
        """Resolve (block_reason, setup_quality, trigger_quality) from regime + alpha modules."""
        # A no-trade / transition regime blocks entry outright; no setup applies.
        if regime is not None and regime.blocks_entry:
            return (regime.no_trade_reason or "regime_transition"), _ZERO, None
        if self.alpha_modules is None or signal.stop_loss is None:
            return None, _HALF, None  # pre-P1B: neutral setup_quality, no block
        ctx = AlphaContext(
            symbol=symbol,
            active_regime=regime.active_regime if regime is not None else ProductionRegime.range,
            regime_confidence=regime.regime_confidence if regime is not None else _HALF,
            direction=signal.type,
            entry=history[-1].close,
            stop=signal.stop_loss,
            target=signal.take_profit,
            candles=history,
            relative_strength_rank_1h=_directional_rank(us.return_rank_1h, signal.type),
            relative_strength_rank_4h=_directional_rank(us.return_rank_4h, signal.type),
            volume_rank=us.volume_rank,
            htf_trend_dir=bias,
        )
        result = evaluate_setup(self.alpha_modules, ctx)
        if result is None:
            return "insufficient_setup_data", _ZERO, None
        if not result.hard_gate_passed:
            return (result.rejection_reason or "setup_rejected"), result.setup_quality, None
        return None, result.setup_quality, result.trigger_quality

    def _try_open(
        self,
        symbol: str,
        signal: Signal,
        candle: Kline,
        result: PortfolioRunResult,
        candidate_id: str,
        strategy_module: str = "",
    ) -> bool:
        """Submit the (next-bar) entry to portfolio risk and open it if approved. Returns opened."""
        # In alpha-generation mode the executing "strategy" is the alpha module that produced it.
        strategy_name = strategy_module or self.strategies[symbol].name
        proposal = TradeProposal.from_signal(
            signal,
            symbol=symbol,
            entry_price=candle.open,
            strategy_name=strategy_name,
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
                symbol, signal, candle, decision.decision.approved_quantity, strategy_name
            )
            pos = self.brokers[symbol].open_position(intent, bar_index=0, when=candle.open_time)
            result.opened += 1
            result.candidates_executed += 1
            # Track this position back to its candidate so the outcome labels its row on close.
            self._open_candidate[symbol] = candidate_id
            self._excursion[symbol] = [_ZERO, _ZERO]
            self._entry_geom[symbol] = (
                pos.entry_ref, pos.risk_per_unit, pos.side == PositionSide.long
            )
            return True
        result.rejected += 1
        reason = decision.decision.reason.value if decision.decision.reason else "unknown"
        result.rejections_by_reason[reason] = result.rejections_by_reason.get(reason, 0) + 1
        return False

    def _update_excursion(self, symbol: str, candle: Kline) -> None:
        geom = self._entry_geom.get(symbol)
        if geom is None:
            return
        entry, rpu, is_long = geom
        if rpu <= 0:
            return
        if is_long:
            favourable, adverse = (candle.high - entry) / rpu, (candle.low - entry) / rpu
        else:
            favourable, adverse = (entry - candle.low) / rpu, (entry - candle.high) / rpu
        mfe, mae = self._excursion[symbol]
        self._excursion[symbol] = [max(mfe, favourable), min(mae, adverse)]

    def _emit_outcome(self, symbol: str, closed: ClosedEconomics) -> None:
        candidate_id = self._open_candidate.pop(symbol, None)
        mfe, mae = self._excursion.pop(symbol, [_ZERO, _ZERO])
        self._entry_geom.pop(symbol, None)
        if candidate_id is None or self.candidate_sink is None:
            return
        self.candidate_sink.update_outcome(
            candidate_id,
            CandidateOutcome(
                realized_R=closed.r_multiple,
                MFE_R=mfe,
                MAE_R=mae,
                hit_stop_first=closed.exit_reason == ExitReason.stop_loss,
                positive_R=closed.r_multiple > 0,
                time_to_exit_bars=closed.bars_held,
            ),
        )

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
        self, symbol: str, signal: Signal, candle: Kline, quantity: Decimal,
        strategy_name: str = "",
    ) -> OrderIntent:
        assert signal.stop_loss is not None  # only entry signals (stop present) reach here
        return OrderIntent(
            client_order_id=build_client_order_id(
                "CBOT_OPUS", f"{symbol}-{candle.open_time:%Y%m%d%H%M%S}"
            ),
            symbol=symbol,
            side=PositionSide(signal.type.value),
            order_type="market",
            quantity=quantity,
            reference_price=candle.open,  # next-bar fill: entry references THIS candle's open
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            strategy_name=strategy_name or self.strategies[symbol].name,
            rationale=signal.rationale,
        )


def _planned_rr(signal: Signal, entry: Decimal) -> Decimal | None:
    if signal.stop_loss is None or signal.take_profit is None:
        return None
    risk = abs(entry - signal.stop_loss)
    if risk <= 0:
        return None
    return abs(signal.take_profit - entry) / risk


def _clamp01(value: Decimal) -> Decimal:
    if value < _ZERO:
        return _ZERO
    if value > _ONE:
        return _ONE
    return value


def _directional_rank(rank: Decimal, direction: SignalType) -> Decimal:
    """Direction-aware relative-strength rank: longs reward leaders, shorts reward laggards."""
    return rank if direction == SignalType.long else _ONE - rank


def _regime_scores_dict(regime: RegimeDecision | None) -> dict[str, str]:
    """The five regime scores as a string dict for candidate persistence (empty if no router)."""
    if regime is None:
        return {}
    return {
        "trend_up": str(regime.trend_up_score),
        "trend_down": str(regime.trend_down_score),
        "range": str(regime.range_score),
        "breakout_expansion": str(regime.breakout_score),
        "no_trade_chop": str(regime.chop_score),
    }


def _infer_timeframe(candles_by_symbol: dict[str, list[Kline]]) -> Timeframe:
    """The basket's candle timeframe (used to size the 1h/4h cross-sectional windows)."""
    for candles in candles_by_symbol.values():
        if candles:
            return candles[0].timeframe
    return Timeframe.m5  # empty basket: harmless default (no features are computed anyway)
