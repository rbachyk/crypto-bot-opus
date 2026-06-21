"""Dashboard-triggered strategy experiments — multi-symbol combined backtests as background jobs.

A `POST /experiments/run` control stores a ``strategy_experiments`` row (``queued``) and hands
it to an :class:`ExperimentScheduler`, which runs it **off the request** (a daemon thread in
prod; inline in tests). The job fetches klines for the whole **basket**, builds the chosen
strategy (a family member) from `strategies.factory`, runs the canonical
:func:`run_multi_symbol_backtest`, and stores the **combined** (across-symbols) metrics so
experiments are directly comparable. ``GET /experiments`` reads them back; the status moves
queued → running → completed/failed.

Research/comparison only — a good result does NOT enable a strategy for demo/live. The kline
fetch is injectable so tests run deterministically (no network, no threads).
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.backtest.multi_symbol import run_multi_symbol_oos
from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.data.carry_fetch import fetch_all_klines
from crypto_trading_bot.db.base import utcnow
from crypto_trading_bot.db.repositories import (
    BotControlStateRepository,
    StrategyExperimentRepository,
)
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline, Timeframe
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.factory import build_strategy
from crypto_trading_bot.strategies.regime_gating import build_regime_gated_strategy
from crypto_trading_bot.strategies.suites import build_suite_from_config


def build_experiment_strategy(strategy_name: str, config: Mapping[str, Any]) -> Strategy:
    """Build the strategy for an experiment.

    * ``suite`` → the cross-family regime-routed combination.
    * any single strategy → **regime-gated by default** (only its allowed regimes), because a
      naked standalone backtest grades a strategy on regimes it was never meant to trade and
      fails by design. ``config["_detector"]`` picks the regime approach (default ``base``);
      ``_detector="none"`` runs it naked for an explicit gated-vs-naked comparison.
    """
    cfg = dict(config)
    detector = str(cfg.pop("_detector", "base"))
    if strategy_name == "suite":
        return build_suite_from_config(cfg, detector="base" if detector == "none" else detector)
    if detector == "none":
        return build_strategy(strategy_name, cfg)
    return build_regime_gated_strategy(strategy_name, cfg, detector=detector)


_log = get_logger("dashboard.experiment_jobs")


class _ExperimentCancelledError(Exception):
    """Raised inside the backtest loop to abort a running job that was cancelled/cleared."""

# (symbols, timeframe, start, end) -> {symbol: klines}
ExperimentFetch = Callable[
    [list[str], Timeframe, datetime, "datetime | None"], dict[str, list[Kline]]
]


@dataclass(frozen=True)
class ExperimentSpec:
    strategy_name: str
    symbols: list[str]
    config: Mapping[str, Any] = field(default_factory=dict)
    timeframe: Timeframe = Timeframe.m5  # 5m is the primary strategy timeframe
    start: datetime | None = None
    end: datetime | None = None
    # Backtests size against realistic capital, not the $100 production assumption: at $100 the
    # exchange minimum order size forces each position far above the intended per-trade risk, so a
    # few losers blow most of the account and the drawdown limit then blocks all further entries —
    # distorting the *measurement*. A larger backtest equity makes min-order-size non-binding so
    # sizing reflects the configured risk fraction. (Real-money safety still uses the $100 setting.)
    starting_equity: Decimal = Decimal("100000")


# Per-symbol kline cache so a *batch* (a screen of N variants, or a suite run of M suites — all
# the same symbols/timeframe/window) downloads each symbol once instead of once per job. Keyed on
# the raw request (``end=None`` stays None, so every job in a batch shares the key); historical
# klines are immutable, so a short TTL is safe. The serial worker hits this on every job after the
# first, turning 12 full re-downloads into one.
_KLINE_TTL_SECONDS = 900.0
_kline_cache: dict[tuple[str, str, str, str | None], tuple[float, list[Kline]]] = {}
_kline_cache_lock = threading.Lock()


def default_experiment_fetch(
    symbols: list[str], timeframe: Timeframe, start: datetime, end: datetime | None
) -> dict[str, list[Kline]]:
    """Fetch real public klines for each symbol in the basket (cached per symbol/window)."""
    out: dict[str, list[Kline]] = {}
    for symbol in symbols:
        key = (symbol, timeframe.value, start.isoformat(), end.isoformat() if end else None)
        with _kline_cache_lock:
            hit = _kline_cache.get(key)
        if hit is not None and (time.monotonic() - hit[0]) < _KLINE_TTL_SECONDS:
            out[symbol] = hit[1]
            continue
        client = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
        try:
            data = fetch_all_klines(
                client,
                symbol,
                timeframe,
                start=start,
                end=end or datetime.now(UTC),
                pace_seconds=0.2,
            )
        finally:
            client.close()
        with _kline_cache_lock:
            _kline_cache[key] = (time.monotonic(), data)
        out[symbol] = data
    return out


def backtest_portfolio_manager(symbols: list[str]) -> PortfolioRiskManager:
    """A permissive backtest portfolio manager: one position per symbol, edge not risk-capped.

    The portfolio caps are deliberately loosened for a *measurement* experiment so the result
    reflects the strategy's combined signal quality, not the risk budget (which is a separate,
    realistic-sizing concern). The per-trade risk engine still sizes each entry conservatively.
    """
    reg = build_symbol_registry(symbols=symbols)
    for symbol in symbols:
        existing = reg.get(symbol)
        if existing is None:
            continue
        reg.upsert(
            replace(
                existing,
                enabled=True,
                allowed_trading_modes=frozenset({TradingMode.backtest}),
            )
        )
    n = max(1, len(symbols))
    return PortfolioRiskManager(
        reg,
        engine=RiskEngine(RiskConfig(max_open_positions=n + 1)),
        config=PortfolioRiskConfig(
            max_total_positions=n,
            max_total_open_positions=n,
            max_total_risk_pct=Decimal("999"),
            max_correlated_risk_pct=Decimal("999"),
        ),
    )


def _emit_runner(sink: EventSink | None, action: str, run_id: str, **extra: object) -> None:
    """Publish a backtest.runner.* event (P2L). No-op without a sink; never raises to the caller."""
    if sink is not None:
        sink.emit(f"backtest.runner.{action}", runner_id=run_id, **extra)


def execute_strategy_experiment(
    database: Database,
    settings: Settings,
    *,
    run_id: str,
    spec: ExperimentSpec,
    fetch: ExperimentFetch = default_experiment_fetch,
    event_sink: EventSink | None = None,
) -> None:
    """Run one multi-symbol combined backtest for ``spec`` and record the comparable result."""
    instance = settings.bot_instance_id
    with database.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=instance)
        if exp is None:
            return
        if exp.status == "cancelled":
            return  # cancelled while queued — don't start it
        exp.status = "running"
        exp.started_at = utcnow()
        exp.progress = 0.0
        session.commit()
    _emit_runner(event_sink, "started", run_id, status="running", progress_percent=0,
                 message=f"{spec.strategy_name} · {len(spec.symbols)} symbols")

    # Persist the live backtest progress (0..1), throttled so a long job updates a handful of
    # times per second at most — enough for a smooth bar without hammering the DB.
    last_write = [0.0, 0.0]  # [monotonic time, fraction]

    # Latest partial stats from the full pass — written alongside progress so the row shows live
    # trade count + net while the (long) backtest is still running, not 0 until it finishes.
    partial_trades = [0]
    partial_net = [Decimal("0")]

    def _stats(trades: int, net: Decimal) -> None:
        partial_trades[0] = trades
        partial_net[0] = net

    def _report(frac: float) -> None:
        # Read the row every checkpoint so a running backtest can be cancelled/cleared mid-run:
        # if the row was marked cancelled or deleted, abort cooperatively (the write is throttled).
        with database.session() as session:
            exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=instance)
            if exp is None or exp.status == "cancelled":
                raise _ExperimentCancelledError
            now = time.monotonic()
            if frac < 1.0 and now - last_write[0] < 1.0 and frac - last_write[1] < 0.02:
                return
            last_write[0], last_write[1] = now, frac
            exp.progress = round(frac, 4)
            exp.trade_count = partial_trades[0]
            exp.net_profit = partial_net[0]
            session.commit()
        _emit_runner(event_sink, "progress", run_id, status="running",
                     progress_percent=int(frac * 100),
                     message=f"trades {partial_trades[0]}")

    try:
        start = spec.start or datetime(2021, 1, 1, tzinfo=UTC)
        candles_by_symbol = fetch(spec.symbols, spec.timeframe, start, spec.end)
        candles_by_symbol = {s: c for s, c in candles_by_symbol.items() if len(c) > 1}
        if not candles_by_symbol:
            raise ValueError("no usable kline data for any requested symbol")
        strategies = {
            symbol: build_experiment_strategy(spec.strategy_name, spec.config)
            for symbol in candles_by_symbol
        }
        oos = run_multi_symbol_oos(
            manager=backtest_portfolio_manager(list(candles_by_symbol)),
            strategies=strategies,
            candles_by_symbol=candles_by_symbol,
            trading_mode=TradingMode.backtest,
            starting_equity=spec.starting_equity,
            progress_cb=_report,
            stats_cb=_stats,
        )
        result = oos.full
        config_version = next(iter(strategies.values())).config_hash()
    except _ExperimentCancelledError:
        # Aborted mid-run by a cancel/clear — leave the row cancelled (or gone); never mark failed.
        _log.info("experiment_cancelled_midrun", run_id=run_id)
        with database.session() as session:
            exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=instance)
            if exp is not None and exp.status != "completed":
                exp.status = "cancelled"
                exp.finished_at = utcnow()
                session.commit()
        _emit_runner(event_sink, "cancelled", run_id, status="cancelled")
        return
    except Exception as exc:
        _log.error("experiment_failed", run_id=run_id, error=str(exc))
        with database.session() as session:
            exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=instance)
            if exp is not None:
                exp.status = "failed"
                exp.error = str(exc)[:500]
                exp.finished_at = utcnow()
                session.commit()
        _emit_runner(event_sink, "failed", run_id, status="failed",
                     summary={"error": str(exc)[:200]})
        return

    m = result.combined
    windows = [c[0].open_time for c in candles_by_symbol.values()] + [
        c[-1].open_time for c in candles_by_symbol.values()
    ]
    with database.session() as session:
        exp = StrategyExperimentRepository(session).by_run_id(run_id, bot_instance_id=instance)
        if exp is not None:
            exp.status = "completed"
            exp.finished_at = utcnow()
            exp.progress = 1.0
            exp.config_version = config_version
            exp.window_start = min(windows)
            exp.window_end = max(windows)
            exp.trade_count = m.trade_count
            exp.net_profit = m.net_profit
            exp.profit_factor = m.profit_factor
            exp.expectancy_r = m.expectancy_r
            exp.win_rate = m.win_rate
            exp.max_drawdown_pct = m.max_drawdown_pct
            # Out-of-sample validation on the COMBINED multi-symbol metrics.
            oos_m = oos.out_of_sample.combined
            exp.oos_passed = oos.gate.passed
            exp.oos_trade_count = oos_m.trade_count
            exp.oos_net_profit = oos_m.net_profit
            exp.oos_expectancy_r = oos_m.expectancy_r
            exp.oos_profit_factor = oos_m.profit_factor
            exp.oos_max_drawdown_pct = oos_m.max_drawdown_pct
            exp.result = oos.to_dict()
            session.commit()
    _emit_runner(event_sink, "completed", run_id, status="completed", progress_percent=100,
                 summary={"trade_count": m.trade_count, "oos_passed": oos.gate.passed})


def recover_interrupted_experiments(
    database: Database, settings: Settings, scheduler: ExperimentScheduler
) -> int:
    """Re-queue experiments orphaned by a restart so a redeploy self-heals (returns the count).

    A dashboard restart kills the in-memory worker, leaving any in-flight job stuck in
    ``running`` forever (and ``queued`` jobs never picked up). On boot we reset those rows to
    ``queued`` and re-submit them. Backtests aren't checkpointed, so this **re-runs from the
    start** (deterministic — same inputs, same result) rather than literally resuming mid-way.

    Order matters: the job that *was* running is re-submitted **first** (so the one you were
    watching resumes first), then the rest in original submission order.
    """
    instance = settings.bot_instance_id
    jobs: list[tuple[str, ExperimentSpec]] = []
    with database.session() as session:
        repo = StrategyExperimentRepository(session)
        rows = [
            r
            for r in repo.recent(bot_instance_id=instance, limit=1000)
            if r.status in ("running", "queued")
        ]
        # Previously-running first (status != "running" sorts after), then oldest-queued first.
        rows.sort(key=lambda r: (r.status != "running", r.created_at))
        for r in rows:
            r.status = "queued"
            r.progress = None
            r.started_at = None
            r.error = None
            jobs.append(
                (
                    r.run_id,
                    ExperimentSpec(
                        strategy_name=r.strategy_name,
                        symbols=list(r.symbols or []),
                        config=dict(r.config or {}),
                        timeframe=Timeframe.from_string(r.timeframe or "1h"),
                        starting_equity=r.starting_equity or Decimal("100000"),
                    ),
                )
            )
        # Recovered jobs are re-queued but the worker is left **paused** so a redeploy never
        # auto-starts a batch — the user resumes when ready (durable, survives the next restart).
        if jobs:
            BotControlStateRepository(session).set_flags(
                bot_instance_id=instance, experiments_paused=True
            )
        session.commit()
    if jobs:
        scheduler.pause()
    for run_id, spec in jobs:
        scheduler.schedule(database=database, settings=settings, run_id=run_id, spec=spec)
    if jobs:
        _log.info("recovered_interrupted_experiments_paused", count=len(jobs))
    return len(jobs)


@dataclass
class _Job:
    database: Database
    settings: Settings
    run_id: str
    spec: ExperimentSpec


class ExperimentScheduler:
    """Runs experiments off the request through a **single serial worker** (inline in tests).

    Backtests are CPU-bound pure Python, so the GIL serializes them regardless — a single FIFO
    worker avoids thread thrash, runs jobs in submit order, and (crucially) lets pending jobs sit
    genuinely ``queued`` so a batch can be cancelled before it starts. The worker is a lazily
    started daemon thread that exits when the queue drains; ``inline=True`` runs synchronously.
    """

    def __init__(
        self, *, fetch: ExperimentFetch = default_experiment_fetch, inline: bool = False,
        event_sink: EventSink | None = None,
    ) -> None:
        self.fetch = fetch
        self.inline = inline
        self.events = event_sink
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        # Set = running; cleared = paused. The worker blocks here before starting each job, so a
        # pause stops *new* backtests (the in-flight one finishes) and the queue is preserved.
        self._running = threading.Event()
        self._running.set()

    def set_event_sink(self, sink: EventSink) -> None:
        """Attach the shared event bus after construction (the app owns the single bus)."""
        self.events = sink

    def pause(self) -> None:
        self._running.clear()
        if self.events is not None:
            self.events.emit("backtest.runner.paused", status="paused", message="paused")

    def resume(self) -> None:
        self._running.set()
        if self.events is not None:
            self.events.emit(
                "backtest.runner.resumed", status="running", message="experiments resumed"
            )
        self._ensure_worker()  # restart the worker if it had drained/exited

    def is_paused(self) -> bool:
        return not self._running.is_set()

    def schedule(
        self, *, database: Database, settings: Settings, run_id: str, spec: ExperimentSpec
    ) -> None:
        job = _Job(database, settings, run_id, spec)
        if self.inline:
            self._run(job)
            return
        self._queue.put(job)
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._loop, name="experiment-worker", daemon=True
                )
                self._worker.start()

    def _loop(self) -> None:
        while True:
            # Block here while paused (so no new job starts), but stay alive to resume.
            if not self._running.wait(timeout=1.0):
                continue
            try:
                job = self._queue.get(timeout=1.0)
            except queue.Empty:
                return  # drained — exit; a later schedule()/resume() restarts the worker
            if not self._running.is_set():  # paused after we pulled — put it back, don't run
                self._queue.put(job)
                continue
            try:
                self._run(job)
            finally:
                self._queue.task_done()

    def _run(self, job: _Job) -> None:
        execute_strategy_experiment(
            job.database, job.settings, run_id=job.run_id, spec=job.spec, fetch=self.fetch,
            event_sink=self.events,
        )
