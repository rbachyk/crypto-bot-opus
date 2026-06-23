"""Dashboard-triggered carry runs — launch a paper carry backtest as a background job.

A `POST /carry/run` control creates a ``carry_runs`` row (``queued``) and hands it to a
:class:`CarryRunScheduler`, which executes it **off the request** (a daemon thread in
production; inline in tests). The job fetches real funding + perp/spot history, runs the full
strategy → risk → paper-broker chain (:class:`CarryRunner`), and writes the result back; the
dashboard polls ``GET /carry/runs`` and the status moves queued → running → completed/failed.

Paper only — no real orders, nothing auto-enabled. The data fetch is injectable so tests run
deterministically with synthetic history (no network, no threads).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.dashboard.events import (
    emit_backtest_runner_event as _emit_runner,
)
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.db.base import utcnow
from crypto_trading_bot.db.repositories import CarryRunRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import FundingRate, Kline, Timeframe
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.execution.carry import (
    CarryRunConfig,
    CarryRunner,
    PaperCarryBroker,
    build_carry_events,
)
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.carry import CarryStrategyConfig, FundingCarryStrategy

_log = get_logger("dashboard.carry_jobs")

# (rates, perp_klines, spot_klines) for a symbol over [start, end].
CarryFetch = Callable[
    [str, datetime, "datetime | None"], tuple[list[FundingRate], list[Kline], list[Kline]]
]


@dataclass(frozen=True)
class CarryRunParams:
    symbol: str = "ETHUSDT"
    start: datetime | None = None
    end: datetime | None = None
    starting_equity: Decimal = Decimal("100")
    open_hurdle: Decimal = Decimal("0.05")
    close_hurdle: Decimal = Decimal("0.02")
    trailing_window: int = 90

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "starting_equity": str(self.starting_equity),
            "open_hurdle": str(self.open_hurdle),
            "close_hurdle": str(self.close_hurdle),
            "trailing_window": self.trailing_window,
        }


def default_carry_fetch(
    symbol: str, start: datetime, end: datetime | None
) -> tuple[list[FundingRate], list[Kline], list[Kline]]:
    """Fetch real public funding + perp/spot 1h klines for a paper carry run."""
    end = end or datetime.now(UTC)
    perp = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
    spot = BybitPublicMarketData(category="spot", allowed_symbols={symbol})
    try:
        rates = fetch_all_funding(perp, symbol, start=start, end=end, pace_seconds=0.2)
        perp_k = fetch_all_klines(
            perp, symbol, Timeframe.h1, start=start, end=end, pace_seconds=0.2
        )
        spot_k = fetch_all_klines(
            spot, symbol, Timeframe.h1, start=start, end=end, pace_seconds=0.2
        )
    finally:
        perp.close()
        spot.close()
    return rates, perp_k, spot_k


def execute_carry_run(
    database: Database,
    settings: Settings,
    *,
    run_id: str,
    params: CarryRunParams,
    fetch: CarryFetch = default_carry_fetch,
    event_sink: EventSink | None = None,
) -> None:
    """Run one paper carry backtest and record the result. Updates status as it progresses."""
    instance = settings.bot_instance_id
    with database.session() as session:
        run = CarryRunRepository(session).by_run_id(run_id, bot_instance_id=instance)
        if run is not None:
            run.status = "running"
            run.started_at = utcnow()
            session.commit()
    _emit_runner(event_sink, "started", run_id, status="running", message=f"carry {params.symbol}")

    try:
        start = params.start or datetime(2021, 1, 1, tzinfo=UTC)
        rates, perp_k, spot_k = fetch(params.symbol, start, params.end)
        events = build_carry_events(rates, perp_k, spot_k)
        if len(events) < 2:
            raise ValueError(
                f"insufficient aligned data (funding={len(rates)}, perp={len(perp_k)}, "
                f"spot={len(spot_k)})"
            )
        runner = CarryRunner(
            symbol=params.symbol,
            strategy=FundingCarryStrategy(
                CarryStrategyConfig(
                    open_hurdle_annualized=params.open_hurdle,
                    close_hurdle_annualized=params.close_hurdle,
                )
            ),
            risk_engine=RiskEngine.from_settings(settings),
            broker=PaperCarryBroker(),
            config=CarryRunConfig(
                starting_equity=params.starting_equity, trailing_window=params.trailing_window
            ),
        )
        result = runner.run(events)
    except Exception as exc:
        _log.error("carry_run_failed", run_id=run_id, error=str(exc))
        with database.session() as session:
            run = CarryRunRepository(session).by_run_id(run_id, bot_instance_id=instance)
            if run is not None:
                run.status = "failed"
                run.error = str(exc)[:500]
                run.finished_at = utcnow()
                session.commit()
        _emit_runner(event_sink, "failed", run_id, status="failed",
                     summary={"error": str(exc)[:200]})
        return

    with database.session() as session:
        run = CarryRunRepository(session).by_run_id(run_id, bot_instance_id=instance)
        if run is not None:
            run.status = "completed"
            run.finished_at = utcnow()
            run.window_start = events[0].funding_time
            run.window_end = events[-1].funding_time
            run.events = result.events
            run.opened = result.opened
            run.unwound = result.unwound
            run.funding_collected = result.funding_collected
            run.fees_paid = result.fees_paid
            run.realized_net_pnl = result.realized_net_pnl
            run.starting_equity = result.starting_equity
            run.ending_equity = result.ending_equity
            run.result = result.to_dict()
            session.commit()
    _emit_runner(event_sink, "completed", run_id, status="completed", progress_percent=100,
                 summary={"realized_net_pnl": str(result.realized_net_pnl)})


class CarryRunScheduler:
    """Schedules carry runs off the request: a daemon thread in prod, inline in tests."""

    def __init__(
        self, *, fetch: CarryFetch = default_carry_fetch, inline: bool = False,
        event_sink: EventSink | None = None, max_concurrent: int = 2,
    ) -> None:
        self.fetch = fetch
        self.inline = inline
        self.events = event_sink
        # Cap concurrent carry runs so a burst of POST /carry/run can't fan out unbounded CPU-bound
        # backtests + network fetches; excess runs block on the semaphore rather than all executing.
        self._slots = threading.Semaphore(max(1, max_concurrent))

    def set_event_sink(self, sink: EventSink) -> None:
        """Attach the shared event bus after construction (the app owns the single bus)."""
        self.events = sink

    def schedule(
        self, *, database: Database, settings: Settings, run_id: str, params: CarryRunParams
    ) -> None:
        def _work() -> None:
            with self._slots:
                execute_carry_run(
                    database, settings, run_id=run_id, params=params, fetch=self.fetch,
                    event_sink=self.events,
                )

        if self.inline:
            _work()
        else:
            threading.Thread(target=_work, name=f"carry-run-{run_id}", daemon=True).start()
