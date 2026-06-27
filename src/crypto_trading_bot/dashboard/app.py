"""FastAPI application factory for the dashboard / read API (Phase 7)."""

from __future__ import annotations

import asyncio
import json
import queue
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from crypto_trading_bot.config.settings import Settings, get_settings
from crypto_trading_bot.dashboard import performance
from crypto_trading_bot.dashboard.auth import make_auth_dependency
from crypto_trading_bot.dashboard.carry_jobs import CarryRunParams, CarryRunScheduler
from crypto_trading_bot.dashboard.events import EventBus
from crypto_trading_bot.dashboard.experiment_jobs import (
    ExperimentScheduler,
    ExperimentSpec,
    build_experiment_strategy,
    recover_interrupted_experiments,
)
from crypto_trading_bot.dashboard.service import DashboardService
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.models import CarryRun, StrategyExperiment
from crypto_trading_bot.db.repositories import BotControlStateRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Timeframe
from crypto_trading_bot.execution.demo_gates import evaluate_demo_gates
from crypto_trading_bot.research.executor import JobActiveError
from crypto_trading_bot.research.service import (
    DEFAULT_ARTIFACTS_DIR,
    ResearchWorkflowService,
    StepBlockedError,
)
from crypto_trading_bot.research.steps import StepContext
from crypto_trading_bot.research.validation import WorkflowInputError
from crypto_trading_bot.research.workflow import WorkflowStep
from crypto_trading_bot.strategies.factory import (
    STRATEGY_FAMILIES,
    family_of,
    strategy_names,
)
from crypto_trading_bot.strategies.regime_gating import regime_approaches
from crypto_trading_bot.strategies.suites import all_variants, enumerate_suites

_TEMPLATES_DIR = Path(__file__).parent / "templates"
_STATIC_DIR = Path(__file__).parent / "static"

# Backtests/experiments size against realistic capital so exchange minimum order size doesn't
# distort per-trade risk on a tiny account (see ExperimentSpec.starting_equity). The $100 figure
# from settings is a real-money safety assumption, deliberately separate from this measurement one.
_DEFAULT_BACKTEST_EQUITY = Decimal("100000")

# SSE keepalive: how long the live loop blocks on the queue before yielding a comment frame so the
# connection (and proxy) stays open and client disconnects are detected promptly.
_SSE_KEEPALIVE_SECONDS = 15.0


def _last_event_seq(request: Request) -> int:
    """Parse the SSE Last-Event-ID header (our seq) so a reconnect replays only what it missed."""
    raw = request.headers.get("last-event-id")
    try:
        return int(raw) if raw is not None else 0
    except ValueError:
        return 0


async def _sse_events(
    bus: EventBus,
    request: Request,
    *,
    run_id: str | None,
    after_seq: int,
    replay_only: bool,
) -> AsyncIterator[str]:
    """Yield SSE frames: first replay the missed backlog, then stream live events with keepalives.

    ``replay_only`` returns the backlog and ends the stream (catch-up / deterministic tests).
    """
    sub = bus.subscribe(run_id)
    try:
        for event in bus.recent(run_id, after_seq=after_seq):
            yield event.to_sse()
        if replay_only:
            return
        while True:
            if await request.is_disconnected():
                return
            try:
                event = await asyncio.to_thread(sub.queue.get, True, _SSE_KEEPALIVE_SECONDS)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            yield event.to_sse()
    finally:
        bus.unsubscribe(sub)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        # A space here usually means a '+' offset was not URL-encoded; recover it.
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "+"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid datetime: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def create_app(
    settings: Settings | None = None,
    *,
    database: Database | None = None,
    carry_run_scheduler: CarryRunScheduler | None = None,
    experiment_scheduler: ExperimentScheduler | None = None,
    research_service: ResearchWorkflowService | None = None,
    recover_interrupted: bool = False,
) -> FastAPI:
    settings = settings or get_settings()
    database = database or Database.from_settings(settings)
    require_auth = make_auth_dependency(settings)
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    carry_scheduler = carry_run_scheduler or CarryRunScheduler()
    exp_scheduler = experiment_scheduler or ExperimentScheduler()
    # Research workflow uses a modest synthetic universe by default (fast, all warmup-blocked -> the
    # gates correctly read NOT ready); a real run is driven by passing input_data_path. The event
    # bus (P2K) carries job/workflow updates to the browser over SSE so the dashboard never polls.
    if research_service is not None:
        research = research_service
        event_bus = research.events if isinstance(research.events, EventBus) else EventBus()
    else:
        event_bus = EventBus()
        research = ResearchWorkflowService(
            database, bot_instance_id=settings.bot_instance_id,
            context=StepContext(
                artifacts_dir=DEFAULT_ARTIFACTS_DIR, synthetic_bars=2400, synthetic_symbols=3
            ),
            event_sink=event_bus,
        )
    # P2L: the experiment/carry runners publish backtest.runner.* events onto the same bus so the
    # dashboard updates over SSE instead of polling.
    carry_scheduler.set_event_sink(event_bus)
    exp_scheduler.set_event_sink(event_bus)
    # Restore a durable pause BEFORE recovery so re-queued jobs don't start until resumed.
    with database.session() as _s:
        _paused = BotControlStateRepository(_s).experiments_paused(
            bot_instance_id=settings.bot_instance_id
        )
    if _paused:
        exp_scheduler.pause()
    # On a real boot (prod entrypoint), re-queue jobs orphaned by the previous restart so a
    # redeploy self-heals instead of leaving an experiment stuck "running" forever. Off by
    # default so tests that seed running/queued rows aren't disturbed. A paused worker keeps the
    # recovered jobs queued until the user resumes — that's how a pause survives a redeploy.
    if recover_interrupted:
        recover_interrupted_experiments(database, settings, exp_scheduler)

    app = FastAPI(title="crypto-trading-bot (opus) dashboard", version="0.1.0")
    app.state.settings = settings
    app.state.database = database
    # Vendored assets (ECharts) — self-hosted so the dashboard works offline on the VPS.
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    def get_session() -> Iterator[Session]:
        with database.session() as session:
            yield session

    def get_service(
        session: Session = Depends(get_session),
        session_id: str | None = Query(None, description="scope analytics to one trading run"),
        mode: str | None = Query(None, description="scope analytics to one trading mode"),
    ) -> DashboardService:
        svc = DashboardService(session, settings)
        svc.set_scope(session_id=session_id, mode=mode)
        return svc

    starting_equity = settings.account_starting_capital_usd

    @app.get("/sessions", dependencies=[Depends(require_auth)])
    def sessions(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.list_sessions()

    # ----------------------------------------------------------- public
    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "bot_instance_id": settings.bot_instance_id}

    # --------------------------------------------------------- read API
    @app.get("/status", dependencies=[Depends(require_auth)])
    def status(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.status()

    @app.get("/config", dependencies=[Depends(require_auth)])
    def config() -> dict[str, Any]:
        return settings.safe_public_config()  # secrets never included

    @app.get("/positions", dependencies=[Depends(require_auth)])
    def positions(
        open_only: bool = False, svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        return svc.list_positions(open_only=open_only)

    @app.get("/orders", dependencies=[Depends(require_auth)])
    def orders(
        limit: int = Query(100, ge=1, le=1000), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        return svc.list_orders(limit=limit)

    @app.get("/fills", dependencies=[Depends(require_auth)])
    def fills(
        limit: int = Query(100, ge=1, le=1000), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        return svc.list_fills(limit=limit)

    @app.get("/trades", dependencies=[Depends(require_auth)])
    def trades(
        start: str | None = None,
        end: str | None = None,
        symbol: str | None = None,
        side: str | None = None,
        strategy: str | None = None,
        mode: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        svc: DashboardService = Depends(get_service),
    ) -> list[dict[str, Any]]:
        return svc.list_trades(
            start=_parse_dt(start),
            end=_parse_dt(end),
            symbol=symbol,
            side=side,
            strategy=strategy,
            mode=mode,
            limit=limit,
            offset=offset,
        )

    @app.get("/signals", dependencies=[Depends(require_auth)])
    def signals(
        limit: int = Query(100, ge=1, le=1000), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        return svc.list_signals(limit=limit)

    @app.get("/decisions", dependencies=[Depends(require_auth)])
    def decisions(
        limit: int = Query(100, ge=1, le=1000), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        return svc.list_decisions(limit=limit)

    def _chart_trades(
        svc: DashboardService, symbol: str | None, strategy: str | None,
        start: str | None, end: str | None,
    ) -> Any:
        return svc.filtered_trades(
            symbol=symbol, strategy=strategy, start=_parse_dt(start), end=_parse_dt(end)
        )

    @app.get("/performance/summary", dependencies=[Depends(require_auth)])
    def performance_summary(
        symbol: str | None = None, strategy: str | None = None,
        start: str | None = None, end: str | None = None,
        svc: DashboardService = Depends(get_service),
    ) -> dict[str, Any]:
        trades = _chart_trades(svc, symbol, strategy, start, end)
        return performance.summarize(trades, starting_equity=starting_equity)

    @app.get("/performance/equity-curve", dependencies=[Depends(require_auth)])
    def equity_curve(
        symbol: str | None = None, strategy: str | None = None,
        start: str | None = None, end: str | None = None,
        svc: DashboardService = Depends(get_service),
    ) -> dict[str, Any]:
        trades = _chart_trades(svc, symbol, strategy, start, end)
        return performance.equity_curve_payload(trades, starting_equity=starting_equity)

    @app.get("/performance/drawdown", dependencies=[Depends(require_auth)])
    def drawdown(
        symbol: str | None = None, strategy: str | None = None,
        start: str | None = None, end: str | None = None,
        svc: DashboardService = Depends(get_service),
    ) -> dict[str, Any]:
        trades = _chart_trades(svc, symbol, strategy, start, end)
        return performance.drawdown_curve_payload(trades, starting_equity=starting_equity)

    @app.get("/performance/timeseries", dependencies=[Depends(require_auth)])
    def performance_timeseries(
        grain: str = Query("day", pattern="^(day|week|month|year)$"),
        symbol: str | None = None, strategy: str | None = None,
        start: str | None = None, end: str | None = None,
        svc: DashboardService = Depends(get_service),
    ) -> dict[str, Any]:
        trades = _chart_trades(svc, symbol, strategy, start, end)
        return performance.timeseries_payload(
            trades, starting_equity=starting_equity, grain=grain
        )

    @app.get("/performance/by-regime", dependencies=[Depends(require_auth)])
    def performance_by_regime(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.performance_by_regime(starting_equity=starting_equity)

    @app.get("/performance/breakdowns", dependencies=[Depends(require_auth)])
    def performance_breakdowns(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Closed-trade metrics sliced by side / strategy / regime / mode / time-of-day.
        return svc.performance_breakdowns(starting_equity=starting_equity)

    @app.get("/performance/daily", dependencies=[Depends(require_auth)])
    def performance_daily(svc: DashboardService = Depends(get_service)) -> list[dict[str, Any]]:
        # Per-day realized net P&L + trade count (calendar heatmap).
        return svc.daily_pnl()

    @app.get("/regime", dependencies=[Depends(require_auth)])
    def regime(svc: DashboardService = Depends(get_service)) -> dict[str, Any] | None:
        # Read-only current market-regime classification (labels/explains only).
        return svc.current_regime()

    @app.get("/strategies", dependencies=[Depends(require_auth)])
    def strategies(svc: DashboardService = Depends(get_service)) -> list[dict[str, Any]]:
        # Read-only strategy registry metadata (version/config/validation/enabled/regimes).
        return svc.list_strategies()

    @app.get("/router", dependencies=[Depends(require_auth)])
    def router(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Read-only router decision (selection only; risk engine remains final authority).
        return svc.router_decision()

    @app.get("/models", dependencies=[Depends(require_auth)])
    def models(svc: DashboardService = Depends(get_service)) -> list[dict[str, Any]]:
        # Read-only ML model registry (no training/promotion controls; none demo/live).
        return svc.list_models()

    @app.get("/symbols", dependencies=[Depends(require_auth)])
    def symbols(svc: DashboardService = Depends(get_service)) -> list[dict[str, Any]]:
        # Read-only per-symbol config + status (Phase 17; only ETHUSDT enabled by default).
        return svc.list_symbols()

    @app.get("/portfolio", dependencies=[Depends(require_auth)])
    def portfolio(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Read-only portfolio-level snapshot (centralized risk remains final authority).
        return svc.portfolio_state()

    @app.get("/performance/by-symbol", dependencies=[Depends(require_auth)])
    def performance_by_symbol(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.performance_by_symbol(starting_equity=starting_equity)

    @app.get("/gate-a", dependencies=[Depends(require_auth)])
    def gate_a(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Read-only latest Gate A results (research evidence; never enables demo/live).
        return svc.gate_a_latest()

    @app.get("/carry", dependencies=[Depends(require_auth)])
    def carry(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Read-only latest funding/basis carry research (evidence; never enables demo/live).
        return svc.carry_latest()

    @app.get("/carry/runs", dependencies=[Depends(require_auth)])
    def carry_runs(
        limit: int = Query(25, ge=1, le=200), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        # Read-only list of dashboard-triggered paper carry runs (status + performance).
        return svc.list_carry_runs(limit=limit)

    @app.post("/carry/run", dependencies=[Depends(require_auth)])
    def carry_run(
        symbol: str = Query("ETHUSDT"),
        start: str | None = Query(None),
        open_hurdle: str = Query("0.05"),
        close_hurdle: str = Query("0.02"),
    ) -> dict[str, Any]:
        # Authenticated control: launch a PAPER carry backtest as a background job.
        params = CarryRunParams(
            symbol=symbol,
            start=_parse_dt(start),
            open_hurdle=Decimal(open_hurdle),
            close_hurdle=Decimal(close_hurdle),
        )
        run_id = new_id()
        with database.session() as session:  # commit the queued row before the worker reads it
            session.add(
                CarryRun(
                    bot_instance_id=settings.bot_instance_id,
                    run_id=run_id,
                    status="queued",
                    mode="paper",
                    symbol=params.symbol,
                    params=params.to_dict(),
                )
            )
        carry_scheduler.schedule(database=database, settings=settings, run_id=run_id, params=params)
        return {"run_id": run_id, "status": "queued", "symbol": params.symbol}

    @app.get("/strategies/families", dependencies=[Depends(require_auth)])
    def strategy_families() -> dict[str, Any]:
        # Available strategies grouped by family + the choices for the run form.
        return {
            "strategies": [{"name": n, "family": STRATEGY_FAMILIES[n]} for n in strategy_names()],
            "detectors": regime_approaches(),
            "timeframes": ["1m", "5m", "15m", "1h", "4h"],
        }

    def _check_detector(detector: str) -> None:
        if detector not in regime_approaches():
            raise HTTPException(status_code=400, detail=f"unknown regime detector: {detector}")

    @app.get("/experiments", dependencies=[Depends(require_auth)])
    def experiments(
        limit: int = Query(100, ge=1, le=500), svc: DashboardService = Depends(get_service)
    ) -> dict[str, Any]:
        # Read-only strategy experiments (multi-symbol combined backtests) for comparison.
        return svc.list_experiments(limit=limit)

    def _launch_experiment(
        strategy: str,
        basket: list[str],
        timeframe: str,
        start: str | None,
        config: dict[str, Any],
        *,
        starting_equity: Decimal = _DEFAULT_BACKTEST_EQUITY,
        family: str | None = None,
        variant: str | None = None,
    ) -> str:
        """Validate, store a queued row (committed), and schedule one experiment → run_id."""
        try:
            build_experiment_strategy(strategy, config)  # validate strategy/suite + config
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        fam = family or ("suite" if strategy == "suite" else family_of(strategy))
        spec = ExperimentSpec(
            strategy_name=strategy,
            symbols=basket,
            config=config,
            timeframe=Timeframe.from_string(timeframe),
            start=_parse_dt(start),
            starting_equity=starting_equity,
        )
        run_id = new_id()
        with database.session() as session:  # commit the queued row before the worker reads it
            session.add(
                StrategyExperiment(
                    bot_instance_id=settings.bot_instance_id,
                    run_id=run_id,
                    status="queued",
                    strategy_name=strategy,
                    family=fam,
                    variant=variant,
                    timeframe=spec.timeframe.value,
                    symbols=basket,
                    starting_equity=starting_equity,
                    config=config,
                )
            )
        exp_scheduler.schedule(database=database, settings=settings, run_id=run_id, spec=spec)
        return run_id

    def _backtest_equity(value: str | None) -> Decimal:
        """Parse the backtest starting-equity query param (defaults to the test capital)."""
        if value is None or not value.strip():
            return _DEFAULT_BACKTEST_EQUITY
        try:
            equity = Decimal(value)
        except (InvalidOperation, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"bad starting_equity: {value}") from exc
        if equity <= 0:
            raise HTTPException(status_code=400, detail="starting_equity must be positive")
        return equity

    def _basket(symbols: str) -> list[str]:
        basket = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        if not basket:
            raise HTTPException(status_code=400, detail="no symbols given")
        return basket

    @app.post("/experiments/run", dependencies=[Depends(require_auth)])
    def experiments_run(
        strategy: str = Query(...),
        symbols: str = Query("BTCUSDT,ETHUSDT,SOLUSDT"),
        timeframe: str = Query("5m"),
        detector: str = Query("base", description="regime-detector approach to gate the strategy"),
        start: str | None = Query(None),
        starting_equity: str | None = Query(None, description="backtest capital (default 100000)"),
        config: str = Query("{}", description="JSON config overrides for the strategy"),
    ) -> dict[str, Any]:
        # Authenticated control: run a strategy (regime-gated by ``detector``) across a basket.
        if strategy not in STRATEGY_FAMILIES:
            raise HTTPException(status_code=400, detail=f"unknown strategy: {strategy}")
        _check_detector(detector)
        try:
            overrides = json.loads(config) if config else {}
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"invalid config JSON: {exc}") from exc
        overrides["_detector"] = detector
        run_id = _launch_experiment(
            strategy, _basket(symbols), timeframe, start, overrides,
            starting_equity=_backtest_equity(starting_equity),
        )
        return {"run_id": run_id, "status": "queued", "strategy": strategy, "config": overrides}

    @app.post("/experiments/sweep", dependencies=[Depends(require_auth)])
    def experiments_sweep(
        strategy: str = Query(...),
        param: str = Query(..., description="config parameter to vary"),
        values: str = Query(..., description="comma-separated values to sweep"),
        symbols: str = Query("BTCUSDT,ETHUSDT,SOLUSDT"),
        timeframe: str = Query("5m"),
        start: str | None = Query(None),
        starting_equity: str | None = Query(None, description="backtest capital (default 100000)"),
    ) -> dict[str, Any]:
        # Authenticated control: fan out one background experiment per value of ``param``.
        if strategy not in STRATEGY_FAMILIES:
            raise HTTPException(status_code=400, detail=f"unknown strategy: {strategy}")
        vals = [v.strip() for v in values.split(",") if v.strip()]
        if not vals:
            raise HTTPException(status_code=400, detail="no values given")
        if len(vals) > 20:
            raise HTTPException(status_code=400, detail="sweep limited to 20 values")
        basket = _basket(symbols)
        equity = _backtest_equity(starting_equity)
        run_ids = [
            _launch_experiment(
                strategy, basket, timeframe, start, {param: v}, starting_equity=equity
            )
            for v in vals
        ]
        return {"strategy": strategy, "param": param, "values": vals, "run_ids": run_ids}

    @app.get("/experiments/suites", dependencies=[Depends(require_auth)])
    def experiments_suites(
        max_per_family: int = Query(2, ge=1, le=5), svc: DashboardService = Depends(get_service)
    ) -> dict[str, Any]:
        # Variant catalog, the (bounded) suites, and the screen-derived viable variants.
        viable = svc.viable_variants(per_family=max_per_family)
        suites = enumerate_suites(only=viable or None, max_per_family=max_per_family)
        return {
            "variants": [v.to_dict() for v in all_variants()],
            "viable_variants": viable,
            "suites": [s.to_dict() for s in suites],
        }

    @app.post("/experiments/variants/screen", dependencies=[Depends(require_auth)])
    def experiments_variants_screen(
        symbols: str = Query("BTCUSDT,ETHUSDT,SOLUSDT"),
        timeframe: str = Query("5m"),
        detector: str = Query("base"),
        start: str | None = Query(None),
        starting_equity: str | None = Query(None, description="backtest capital (default 100000)"),
    ) -> dict[str, Any]:
        # Screen each enabled variant individually (regime-gated by ``detector``), so only the
        # viable ones combine into suites (the anti-exponential step).
        _check_detector(detector)
        basket = _basket(symbols)
        equity = _backtest_equity(starting_equity)
        run_ids = [
            _launch_experiment(
                v.strategy_name, basket, timeframe, start, {**v.config, "_detector": detector},
                starting_equity=equity, family=v.family, variant=v.name,
            )
            for v in all_variants()
            if v.enabled
        ]
        return {"variants_screened": len(run_ids), "run_ids": run_ids}

    @app.post("/experiments/suites/run", dependencies=[Depends(require_auth)])
    def experiments_suites_run(
        symbols: str = Query("BTCUSDT,ETHUSDT,SOLUSDT"),
        timeframe: str = Query("5m"),
        detector: str = Query("base"),
        start: str | None = Query(None),
        starting_equity: str | None = Query(None, description="backtest capital (default 100000)"),
        top: int = Query(2, ge=1, le=5, description="top variants per family (from the screen)"),
        svc: DashboardService = Depends(get_service),
    ) -> dict[str, Any]:
        # Authenticated control: fan out one background backtest per cross-family suite. The
        # product is bounded — only the top-``top`` screened variants per family combine (or the
        # first ``top`` enabled if no screen exists yet), so adding variants never explodes it.
        _check_detector(detector)
        basket = _basket(symbols)
        equity = _backtest_equity(starting_equity)
        viable = svc.viable_variants(per_family=top)
        suites = enumerate_suites(only=viable or None, max_per_family=top)
        run_ids = [
            _launch_experiment(
                "suite", basket, timeframe, start, {**s.variant_by_family, "_detector": detector},
                starting_equity=equity,
            )
            for s in suites
        ]
        return {"suites": len(suites), "viable_variants": viable, "run_ids": run_ids}

    @app.post("/experiments/cancel", dependencies=[Depends(require_auth)])
    def experiments_cancel(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Cancel every queued AND running experiment (a running backtest aborts at its next
        # checkpoint, within ~a second).
        result = svc.cancel_pending_experiments()
        event_bus.emit("backtest.runner.cancelled", status="cancelled", summary=result)
        return result

    @app.post("/experiments/clear", dependencies=[Depends(require_auth)])
    def experiments_clear(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Delete every experiment row (empties the queue; a running job aborts), then un-pause the
        # worker so the cleared queue is ready for new runs. Irreversible.
        result = svc.clear_all_experiments()
        exp_scheduler.resume()
        event_bus.emit("backtest.runner.deleted", status="deleted", summary=result)
        return result

    @app.post("/experiments/pause", dependencies=[Depends(require_auth)])
    def experiments_pause(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        # Stop starting new backtests (the in-flight one finishes); durable across redeploys.
        svc.set_experiments_paused(True)
        exp_scheduler.pause()
        return {"paused": True}

    @app.post("/experiments/resume", dependencies=[Depends(require_auth)])
    def experiments_resume(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        svc.set_experiments_paused(False)
        exp_scheduler.resume()
        return {"paused": False}

    @app.get("/logs/recent", dependencies=[Depends(require_auth)])
    def logs_recent(
        limit: int = Query(50, ge=1, le=500), svc: DashboardService = Depends(get_service)
    ) -> list[dict[str, Any]]:
        # Structured app logs go to stdout/files; the queryable audit log is the DB.
        return svc.list_audit(limit=limit)

    @app.get("/audit", dependencies=[Depends(require_auth)])
    def audit(
        event_type: str | None = None,
        limit: int = Query(100, ge=1, le=1000),
        svc: DashboardService = Depends(get_service),
    ) -> list[dict[str, Any]]:
        return svc.list_audit(event_type=event_type, limit=limit)

    # ------------------------------------------------- controls (auth'd)
    @app.post("/bot/pause", dependencies=[Depends(require_auth)])
    def bot_pause(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.pause()

    @app.post("/bot/resume", dependencies=[Depends(require_auth)])
    def bot_resume(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.resume()

    @app.post("/bot/emergency-stop", dependencies=[Depends(require_auth)])
    def bot_emergency_stop(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.emergency_stop()

    @app.post("/bot/clear-emergency-stop", dependencies=[Depends(require_auth)])
    def bot_clear_emergency_stop(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.clear_emergency_stop()

    @app.post("/bot/flatten", dependencies=[Depends(require_auth)])
    def bot_flatten(svc: DashboardService = Depends(get_service)) -> dict[str, Any]:
        return svc.flatten()

    # ----------------------------------------------- research workflow (P2B)
    def _research_run_or_404(run_id: str) -> Any:
        run = research.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"workflow not found: {run_id}")
        return run

    @app.get("/api/research/workflows", dependencies=[Depends(require_auth)])
    def research_list() -> dict[str, Any]:
        return {
            "workflows": research.list_run_summaries(),
            "reaper": research.reaper_status(),
            "note": "research-only - no demo/mainnet trading is started from these steps",
        }

    @app.get("/api/research/historical-data/discover", dependencies=[Depends(require_auth)])
    def research_discover() -> dict[str, Any]:
        return research.discover_historical()

    @app.get("/api/research/historical-data/coverage", dependencies=[Depends(require_auth)])
    def research_coverage(
        start: str | None = Query(None), end: str | None = Query(None)
    ) -> dict[str, Any]:
        return research.coverage_historical(start=start, end=end)

    @app.get("/api/research/worker/status", dependencies=[Depends(require_auth)])
    def research_worker_status() -> dict[str, Any]:
        return research.worker_status()

    @app.get("/api/research/operational-readiness", dependencies=[Depends(require_auth)])
    def research_operational_readiness() -> dict[str, Any]:
        return research.operational_readiness()

    @app.get("/api/research/next-action", dependencies=[Depends(require_auth)])
    def research_next_action(run_id: str | None = Query(None)) -> dict[str, Any]:
        return research.next_action(run_id)

    @app.get("/api/research/preflight", dependencies=[Depends(require_auth)])
    def research_preflight(
        input_data_path: str | None = Query(None),
        start: str | None = Query(None),
        end: str | None = Query(None),
        universe_size: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        return research.preflight(
            input_data_path=input_data_path, start_date=start, end_date=end,
            universe_size=universe_size,
        ).to_dict()

    @app.post("/api/research/jobs/reap-stale", dependencies=[Depends(require_auth)])
    def research_reap(stale_after_seconds: int | None = Query(None, ge=1)) -> dict[str, Any]:
        return research.reap_stale_jobs(stale_after_seconds=stale_after_seconds).to_dict()

    @app.post("/api/research/workflows", dependencies=[Depends(require_auth)])
    def research_create(
        input_data_path: str | None = Query(None),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        # Omitted -> the service uses its configured required universe size (50 in production).
        universe_size: int | None = Query(None, ge=1, le=200),
    ) -> dict[str, Any]:
        try:
            run = research.create_run(
                input_data_path=input_data_path, start_date=start_date,
                end_date=end_date, universe_size=universe_size,
            )
        except WorkflowInputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return run.to_dict()

    @app.get("/api/research/workflows/{run_id}", dependencies=[Depends(require_auth)])
    def research_get(run_id: str) -> dict[str, Any]:
        return _research_run_or_404(run_id).to_dict()

    @app.delete("/api/research/workflows/{run_id}", dependencies=[Depends(require_auth)])
    def research_delete(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        research.delete_run(run_id)
        return {"deleted": True, "run_id": run_id}

    @app.get("/api/research/workflows/{run_id}/steps", dependencies=[Depends(require_auth)])
    def research_steps(run_id: str) -> dict[str, Any]:
        run = _research_run_or_404(run_id)
        return {"run_id": run_id, "steps": run.to_dict()["steps"]}

    @app.post(
        "/api/research/workflows/{run_id}/steps/{step_id}/run",
        status_code=202,
        dependencies=[Depends(require_auth)],
    )
    def research_run_step(run_id: str, step_id: str) -> dict[str, Any]:
        try:
            step = WorkflowStep(step_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"unknown step: {step_id}") from exc
        _research_run_or_404(run_id)  # 404 first if the run is missing
        try:
            # Enqueue for the background worker - returns 202 immediately; the long step runs off
            # the request. A blocked step, or a run with an active job, is rejected (409).
            job = research.enqueue_step(run_id, step)
        except StepBlockedError as exc:
            raise HTTPException(status_code=409, detail=exc.reason) from exc
        except JobActiveError as exc:
            raise HTTPException(status_code=409, detail="another job is already active") from exc
        return {"accepted": True, "job_id": job.job_id, "status": job.status.value}

    @app.get("/api/research/workflows/{run_id}/jobs", dependencies=[Depends(require_auth)])
    def research_jobs(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return {"run_id": run_id, "jobs": [j.to_dict() for j in research.list_jobs(run_id)]}

    @app.get(
        "/api/research/workflows/{run_id}/jobs/{job_id}", dependencies=[Depends(require_auth)]
    )
    def research_job(run_id: str, job_id: str) -> dict[str, Any]:
        job = research.get_job(job_id)
        if job is None or job.run_id != run_id:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
        return job.to_dict()

    @app.post(
        "/api/research/workflows/{run_id}/jobs/{job_id}/cancel",
        dependencies=[Depends(require_auth)],
    )
    def research_cancel_job(run_id: str, job_id: str) -> dict[str, Any]:
        try:
            return research.cancel_job(run_id, job_id).to_dict()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}") from exc

    @app.delete(
        "/api/research/workflows/{run_id}/jobs/{job_id}", dependencies=[Depends(require_auth)]
    )
    def research_delete_job(run_id: str, job_id: str) -> dict[str, Any]:
        try:
            research.delete_job(run_id, job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}") from exc
        except JobActiveError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"run_id": run_id, "job_id": job_id, "status": "DELETED"}

    @app.post(
        "/api/research/workflows/{run_id}/jobs/{job_id}/{action}",
        dependencies=[Depends(require_auth)],
    )
    def research_job_control(run_id: str, job_id: str, action: str) -> dict[str, Any]:
        # Pause/resume are part of the P2K control contract but are not safe to interrupt a
        # research step mid-run, so they are advertised-but-disabled with an explicit reason.
        if action in ("pause", "resume"):
            raise HTTPException(
                status_code=409,
                detail=f"{action} disabled: not_supported_for_this_step_yet",
            )
        raise HTTPException(status_code=404, detail=f"unknown job action: {action}")

    @app.get("/api/events/stream", dependencies=[Depends(require_auth)])
    async def events_stream(
        request: Request,
        run_id: str | None = Query(None),
        replay_only: bool = Query(False),
    ) -> StreamingResponse:
        return StreamingResponse(
            _sse_events(
                event_bus, request, run_id=run_id,
                after_seq=_last_event_seq(request), replay_only=replay_only,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get(
        "/api/research/workflows/{run_id}/events", dependencies=[Depends(require_auth)]
    )
    async def research_workflow_events(
        request: Request, run_id: str, replay_only: bool = Query(False)
    ) -> StreamingResponse:
        return StreamingResponse(
            _sse_events(
                event_bus, request, run_id=run_id,
                after_seq=_last_event_seq(request), replay_only=replay_only,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/research/workflows/{run_id}/artifacts", dependencies=[Depends(require_auth)])
    def research_artifacts(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        # Records track current vs superseded across reruns; never exposes an absolute path.
        return {
            "run_id": run_id,
            "artifacts": research.artifact_records(run_id),
            "base_dir": str(DEFAULT_ARTIFACTS_DIR),
        }

    @app.get(
        "/api/research/workflows/{run_id}/artifacts/{artifact_name}/metadata",
        dependencies=[Depends(require_auth)],
    )
    def research_artifact_metadata(run_id: str, artifact_name: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        try:
            return research.artifact_metadata(run_id, artifact_name)
        except WorkflowInputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"artifact not found: {artifact_name}") \
                from exc

    @app.get(
        "/api/research/workflows/{run_id}/artifacts/{artifact_name}/preview",
        dependencies=[Depends(require_auth)],
    )
    def research_artifact_preview(run_id: str, artifact_name: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        try:
            return research.artifact_preview(run_id, artifact_name).to_dict()
        except WorkflowInputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"artifact not found: {artifact_name}") \
                from exc

    @app.get("/api/research/workflows/{run_id}/gates", dependencies=[Depends(require_auth)])
    def research_gates(run_id: str) -> dict[str, Any]:
        run = _research_run_or_404(run_id)
        g = run.gate_results
        gate_a = research.gate_a(run_id)
        return {
            "run_id": run_id,
            "gate_results": g,
            "gate_a": gate_a,
            "summary": {
                "historical_data_quality_passed": g.get("historical_data_quality_passed"),
                "selected_universe_size": g.get("selected_universe_size"),
                "total_candidates": g.get("total_candidates"),
                "executed_selected_candidates": g.get("executed_selected_candidates"),
                "candidates_with_outcome_labels": g.get("candidates_with_outcome_labels"),
                "date_range_days": g.get("date_range_days"),
                "label_leakage_check_passed": g.get("label_leakage_check_passed"),
                "timeframe_data_quality_passed": g.get("timeframe_data_quality_passed"),
                "gate_a_passed": gate_a["gate_a_passed"],
                "gate_a_blockers": gate_a["gate_a_blockers"],
                "ml_ready": g.get("ml_ready", False),
                "ml_blockers": g.get("ml_blockers", []),
                "universe_source": g.get("universe_source"),
                "universe_gate_passed": g.get("universe_gate_passed"),
                "demo_universe_ready": g.get("demo_universe_ready", False),
            },
        }

    @app.get("/api/research/workflows/{run_id}/universe", dependencies=[Depends(require_auth)])
    def research_universe(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return research.universe_panel(run_id)

    @app.post(
        "/api/research/workflows/{run_id}/universe/health-check",
        dependencies=[Depends(require_auth)],
    )
    def research_universe_health_check(run_id: str) -> dict[str, Any]:
        # P2L: on-demand daily health against live public 24h volume (no polling; never re-selects).
        _research_run_or_404(run_id)
        return research.universe_health_check(run_id)

    @app.post(
        "/api/research/workflows/{run_id}/paper-session", dependencies=[Depends(require_auth)]
    )
    def research_paper_session_start(run_id: str) -> dict[str, Any]:
        # P2M: launch a health-gated paper session (paper only; demo stays locked). Progress and
        # completion arrive over SSE paper.runner.* events.
        _research_run_or_404(run_id)
        return research.start_paper_session(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/paper-session", dependencies=[Depends(require_auth)]
    )
    def research_paper_session_report(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return research.paper_session_report(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/gate-b", dependencies=[Depends(require_auth)]
    )
    def research_gate_b(run_id: str) -> dict[str, Any]:
        # P2N: Gate B (paper -> shadow) readiness over accumulated paper sessions; shadow locked.
        _research_run_or_404(run_id)
        return research.gate_b(run_id)

    @app.post(
        "/api/research/workflows/{run_id}/shadow-session", dependencies=[Depends(require_auth)]
    )
    def research_shadow_session_start(run_id: str) -> dict[str, Any]:
        # P2O: shadow session — theoretical order intents only, no fills, demo locked.
        _research_run_or_404(run_id)
        return research.start_shadow_session(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/shadow-session", dependencies=[Depends(require_auth)]
    )
    def research_shadow_session_report(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return research.shadow_session_report(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/gate-c", dependencies=[Depends(require_auth)]
    )
    def research_gate_c(run_id: str) -> dict[str, Any]:
        # P2O: Gate C (shadow -> demo) readiness over accumulated shadow sessions; demo locked.
        _research_run_or_404(run_id)
        return research.gate_c(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/demo-readiness", dependencies=[Depends(require_auth)]
    )
    def research_demo_readiness(run_id: str) -> dict[str, Any]:
        # P2P: report whether the canonical demo runner COULD place demo orders (all hard gates).
        # Read-only — this never places an order; demo is disabled by default and never mainnet.
        _research_run_or_404(run_id)
        gate_c = research.gate_c(run_id)["gate_c"]
        gate_c_passed = bool(gate_c.get("passed")) if isinstance(gate_c, dict) else False
        universe = research.universe_panel(run_id).get("universe")
        demo_eligible = bool(universe.get("is_demo_live_eligible")) if isinstance(universe, dict) \
            else False
        gates = evaluate_demo_gates(
            trading_mode=settings.trading_mode, environment=settings.environment,
            enable_demo_trading=settings.enable_demo_trading,
            has_demo_credentials=settings.has_demo_credentials,
            order_client_id_prefix=settings.order_client_id_prefix,
            bot_instance_id=settings.bot_instance_id,
            emergency_stop_active=settings.emergency_stop_active,
            gate_c_passed=gate_c_passed,
            universe_demo_eligible=demo_eligible,
        )
        return {
            "run_id": run_id, "demo_gates": gates.to_dict(),
            "demo_locked": not gates.allowed, "mainnet": False,
            "note": "demo places test orders only on Bybit demo; mainnet is never permitted here",
        }

    def _demo_gates_for(run_id: str):  # type: ignore[no-untyped-def]
        gate_c = research.gate_c(run_id)["gate_c"]
        gate_c_passed = bool(gate_c.get("passed")) if isinstance(gate_c, dict) else False
        universe = research.universe_panel(run_id).get("universe")
        demo_eligible = bool(universe.get("is_demo_live_eligible")) \
            if isinstance(universe, dict) else False
        return evaluate_demo_gates(
            trading_mode=settings.trading_mode, environment=settings.environment,
            enable_demo_trading=settings.enable_demo_trading,
            has_demo_credentials=settings.has_demo_credentials,
            order_client_id_prefix=settings.order_client_id_prefix,
            bot_instance_id=settings.bot_instance_id,
            emergency_stop_active=settings.emergency_stop_active,
            gate_c_passed=gate_c_passed, universe_demo_eligible=demo_eligible,
        )

    @app.post(
        "/api/research/workflows/{run_id}/demo-session", dependencies=[Depends(require_auth)]
    )
    def research_demo_session_start(run_id: str, place: bool = Query(False)) -> dict[str, Any]:
        # P2P-wire: canonical demo path (candidate -> portfolio risk -> demo adapter), DRY-RUN by
        # default. A real demo order is sent only when ALL gates pass AND ?place=true; otherwise an
        # in-memory adapter is used so nothing reaches the network. Mainnet is never reachable.
        _research_run_or_404(run_id)
        gates = _demo_gates_for(run_id)
        if gates.allowed and place:
            from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
            adapter: Any = BybitDemoExecutionClient.from_settings(settings)
        else:
            from crypto_trading_bot.execution.demo_execution_adapter import (
                FakeDemoExecutionAdapter,
            )
            adapter = FakeDemoExecutionAdapter(order_prefix=settings.order_client_id_prefix)
        return research.start_demo_session(
            run_id, demo_gates=gates, adapter=adapter, place=place,
        )

    @app.get(
        "/api/research/workflows/{run_id}/demo-session", dependencies=[Depends(require_auth)]
    )
    def research_demo_session_report(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return research.demo_session_report(run_id)

    @app.get("/api/research/workflows/{run_id}/gate-a", dependencies=[Depends(require_auth)])
    def research_gate_a(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        return research.gate_a(run_id)

    @app.get(
        "/api/research/workflows/{run_id}/trade-metrics", dependencies=[Depends(require_auth)]
    )
    def research_trade_metrics(run_id: str) -> dict[str, Any]:
        # Backtest R-multiple trade metrics (CANDIDATE_GENERATION artifact), grouped by symbol /
        # strategy / side / day / week / month for the executed and passing populations. Backtest-
        # only; live/paper/demo analytics come from the DB performance endpoints (scoped by mode).
        _research_run_or_404(run_id)
        return research.trade_metrics(run_id)

    @app.post(
        "/api/research/workflows/{run_id}/candidate-generation/dry-run",
        dependencies=[Depends(require_auth)],
    )
    def research_dry_run(run_id: str) -> dict[str, Any]:
        _research_run_or_404(run_id)
        try:
            return research.dry_run_candidate_generation(run_id)
        except StepBlockedError as exc:
            raise HTTPException(status_code=409, detail=exc.reason) from exc

    # ------------------------------------------------------- dashboard UI
    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def index(request: Request) -> Any:
        return templates.TemplateResponse(
            request, "index.html", {"public_url": settings.public_dashboard_url}
        )

    # Avoid noisy 500s for a missing favicon when viewed in a browser.
    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> dict[str, str]:
        raise HTTPException(status_code=404, detail="no favicon")

    return app
