"""Research workflow step implementations (P2B) - reuse the P2A building blocks, write artifacts.

Each step reads the run's inputs (or prior artifacts), does its work using
the existing data/scoring building blocks, writes its artifact(s) under
``data/research_runs/<run_id>/``, and returns a :class:`StepResult`. Steps never place orders, start
demo/mainnet, or fetch private account data - research-only, local files only (CLAUDE.md §9, P2B).

The heavy candidate-generation runs the multi-timeframe runner once and writes both
``candidate_events.csv`` and the full ``candidate_dataset_report.json``; the later gate/diagnostic
steps slice that report so they stay cheap and independent across API requests.
"""

from __future__ import annotations

import bisect
import csv
import json
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.analytics import r_metrics
from crypto_trading_bot.analytics.entry_quality import (
    CandidateRecord,
    entry_quality_breakdown,
)
from crypto_trading_bot.analytics.metrics import compute_metrics
from crypto_trading_bot.backtest.models import BacktestTrade
from crypto_trading_bot.data.historical_csv import (
    SymbolDataQuality,
    aggregate_quality,
    iter_klines,
    load_directory,
    load_quality,
    load_symbol_csv,
    missing_symbol_quality,
    resolve_csv_path,
)
from crypto_trading_bot.data.timeframes import (
    MIN_1H_BARS,
    MIN_4H_BARS,
    MIN_5M_BARS,
    MIN_15M_BARS,
    build_timeframes,
)
from crypto_trading_bot.data.universe import build_universe
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner, PortfolioRunResult
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.ml.candidate_dataset import (
    candidate_to_event,
    simulate_candidate_outcome,
)
from crypto_trading_bot.ml.signal_quality import (
    FEATURE_SET_VERSION,
    MODEL_VERSION,
    SIGNAL_QUALITY_FEATURES,
    SignalQualityModel,
)
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.ml_confidence import (
    DIRECTIONAL_EFFICIENCY_HORIZON_5M,
    REGIME_CONFIDENCE_FEATURES,
    RegimeConfidenceModel,
    directional_efficiency_label,
)
from crypto_trading_bot.regime.ml_confidence import (
    MODEL_VERSION as REGIME_CONFIDENCE_MODEL_VERSION,
)
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research import universe_state
from crypto_trading_bot.research.gate_a import evaluate_gate_a, gate_a_report
from crypto_trading_bot.research.promotion_gate import (
    CandidateLabelRow,
    baseline_comparison,
)
from crypto_trading_bot.research.universe_gate import evaluate_universe_gate
from crypto_trading_bot.research.universe_policy import (
    DEMO_LIVE_MIN_LOOKBACK_DAYS,
    SymbolLiquidity,
    UniverseTier,
    UniverseVersion,
    liquidity_from_candles,
)
from crypto_trading_bot.research.universe_policy import (
    build_universe as build_versioned_universe,
)
from crypto_trading_bot.research.universe_rotation import SymbolActivity
from crypto_trading_bot.research.workflow import StepStatus, WorkflowRun, WorkflowStep
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.scoring.diagnostics import (
    ml_readiness,
    outcome_bucket_report,
    score_bucket_report,
    timeframe_data_quality,
    validate_outcome_labels,
)
from crypto_trading_bot.scoring.hybrid_score import ml_score
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus
from crypto_trading_bot.strategies.base import Signal, SignalType, Strategy

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_REPORT_FILE = "candidate_dataset_report.json"
logger = get_logger(__name__)

# Fixed forward horizon for independent candidate labelling (1m bars). 288 = 24h: long enough for a
# 5m-cycle setup to reach its target/stop, short enough that the label is a consistent forward
# window rather than calendar-position-dependent (CLAUDE.md §12).
LABEL_MAX_HOLDING_BARS = 288


@dataclass
class StepResult:
    passed: bool
    summary: dict[str, object] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)  # name -> filename
    gate_results: dict[str, object] = field(default_factory=dict)
    selected_symbols: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class StepContext:
    """Execution config: where artifacts go, the synthetic universe size, and download settings."""

    artifacts_dir: Path
    synthetic_bars: int = 7500
    synthetic_symbols: int = 5
    # P2H acquisition: where downloaded <SYMBOL>_1m.csv files go, the public client factory, and
    # the (prod-default 50/30) download universe size + minimum days. Tests shrink these.
    historical_dir: Path | None = None
    market_client_factory: Callable[[], object] | None = None
    download_universe_size: int = 50
    min_download_days: int = 30
    download_request_delay_seconds: float = 0.25
    # Real dashboard runs require a public market client; only tests/dev may write synthetic CSVs.
    allow_synthetic_download: bool = False
    # Monthly universe rotation: when on, SYMBOL_SELECTION freezes the universe across runs and
    # rotates the bottom 5 once per month (CANDIDATE_GENERATION feeds back per-symbol activity). Off
    # by default so existing callers/tests keep the per-run fresh-selection behaviour; the dashboard
    # enables it (UNIVERSE_ROTATION_ENABLED).
    universe_rotation_enabled: bool = False
    # CANDIDATE_GENERATION streams the replay in time chunks of this many days (per-symbol rolling
    # buffers) so a multi-year x 50-symbol run never holds all ~100M candles at once. A run whose
    # window fits in one chunk (or has no explicit dates, e.g. offline tests) loads once, unchanged.
    candidate_chunk_days: int = 180


class StepCancelledError(Exception):
    """Raised inside a step when the job's cancel flag is set at a safe checkpoint."""


@dataclass
class Progress:
    """Monotonic progress reporter + cooperative cancel check, passed into each step.

    Calling ``progress(pct, message)`` clamps ``pct`` to be non-decreasing, reports it, then raises
    :class:`StepCancelledError` if a cancel has been requested - so a step cancels between
    work simply by reporting progress.
    """

    on_update: Callable[[int, str], None] = lambda pct, msg: None
    on_cancel: Callable[[], bool] = lambda: False
    _last: int = 0

    def __call__(self, pct: int, message: str) -> None:
        pct = max(self._last, min(100, pct))
        self._last = pct
        self.on_update(pct, message)
        if self.on_cancel():
            raise StepCancelledError


class _WarmupOnly(Strategy):
    """Placeholder strategy used only for broker keys + replay warmup (P2J).

    Candidates are GENERATED by the alpha modules (real long/short geometry + module name) via the
    canonical decision path in :class:`PortfolioPaperRunner`; this strategy never emits an entry, so
    no candidate is ever attributed to ``always_long``.
    """

    name = "warmup_only"

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return Signal(SignalType.flat)


# --------------------------------------------------------------- data sources
def effective_historical_data_path(run: WorkflowRun, ctx: StepContext) -> Path | None:
    """The single canonical 1m-CSV source for all post-download steps (P2I).

    A real run points at ``input_data_path``; otherwise, once DOWNLOAD_VALIDATION has passed, the
    files HISTORICAL_DOWNLOAD wrote are canonical. There is **no** synthetic-universe fallback -
    if neither is available the steps get ``None`` and fail rather than silently inventing data.
    """
    if run.input_data_path:
        return Path(run.input_data_path)
    if run.steps[WorkflowStep.download_validation].status == StepStatus.passed:
        try:
            out = _read_artifact(ctx, run, "historical_download_report.json").get("out_dir")
        except (OSError, ValueError, KeyError):
            out = None
        if isinstance(out, str) and out:
            return Path(out)
        hd = _historical_dir(ctx)
        if hd.exists():
            return hd
    return None


def required_universe_size(run: WorkflowRun) -> int:
    """The mandatory universe size every downstream step must hit (P2J-fix: run.universe_size==50).

    Tied to ``run.universe_size`` (validated to 50 for real runs at creation), NOT to however many
    symbols happen to be selected - so a 3-symbol selection can never satisfy a 50-symbol gate.
    """
    return run.universe_size


def require_selected_symbols_50(run: WorkflowRun) -> str | None:
    """``None`` if exactly ``universe_size`` symbols are selected, else the hard-fail reason."""
    if len(run.selected_symbols) != required_universe_size(run):
        return "selected_symbols_not_50"
    return None


def _required_symbols(run: WorkflowRun) -> list[str]:
    """The selected universe every downstream step must fully account for (SYMBOL/UNIVERSE)."""
    return list(run.selected_symbols)


def _load_candles(run: WorkflowRun, ctx: StepContext) -> dict[str, list[Kline]]:
    """Selected-universe 1m candles, read from the canonical downloaded files (P2I).

    Same ``<SYMBOL>_1m.csv`` set DOWNLOAD_VALIDATION checked - one coherent dataset for data
    validation, universe, timeframes and candidates. Never a synthetic universe.
    """
    data_dir = effective_historical_data_path(run, ctx)
    if data_dir is None:
        return {}
    symbols = _required_symbols(run)[: run.universe_size]
    results = load_directory(data_dir, symbols)
    return {s: r.candles for s, r in results.items() if r.candles}


def _write_json(ctx: StepContext, run: WorkflowRun, name: str, payload: object) -> str:
    run_dir = ctx.artifacts_dir / run.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / name).write_text(json.dumps(payload, indent=2, default=str))
    return name


def _read_report(ctx: StepContext, run: WorkflowRun) -> dict[str, object]:
    return json.loads((ctx.artifacts_dir / run.run_id / _REPORT_FILE).read_text())


# ------------------------------------------------------- acquisition (P2H)
def _historical_dir(ctx: StepContext) -> Path:
    return ctx.historical_dir or (ctx.artifacts_dir.parent / "historical")


def _read_artifact(ctx: StepContext, run: WorkflowRun, name: str) -> dict[str, object]:
    return json.loads((ctx.artifacts_dir / run.run_id / name).read_text())


def _as_str_list(value: object) -> list[str]:
    return [str(x) for x in value] if isinstance(value, list) else []


def _run_dates(run: WorkflowRun) -> tuple[datetime | None, datetime | None]:
    def parse(value: str | None) -> datetime | None:
        if not value:
            return None
        return datetime.fromisoformat(value).replace(tzinfo=UTC) if "T" not in value else (
            datetime.fromisoformat(value)
        )

    return parse(run.start_date), parse(run.end_date)


def _market_client(ctx: StepContext, run: WorkflowRun) -> object | None:
    """The public client - only for a real historical run; offline runs never hit the network."""
    if not run.input_data_path:
        return None
    return ctx.market_client_factory() if ctx.market_client_factory else None


def step_symbol_discovery(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(30, "fetching public USDT-perpetual instruments")
    discovery = acq.discover_symbols(_market_client(ctx, run))  # type: ignore[arg-type]
    prog(70, "writing symbol_discovery")
    name = _write_json(ctx, run, "symbol_discovery.json", discovery)
    prog(100, "done")
    symbols = discovery["usdt_perpetual_symbols"]
    return StepResult(
        passed=bool(symbols),
        summary={
            "symbols_found": discovery["symbols_found"],
            "usdt_perpetual_symbols": len(symbols),  # type: ignore[arg-type]
            "source": discovery["source"],
        },
        artifacts={"symbol_discovery": name},
        gate_results={"symbol_discovery_source": discovery["source"]},
    )


def step_symbol_selection(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(40, "reading discovery")
    discovery = _read_artifact(ctx, run, "symbol_discovery.json")
    # Drop symbols listed after the window start so we never select one that cannot cover the
    # requested range (and would fail DOWNLOAD_VALIDATION, forcing a re-selection).
    start, end = _run_dates(run)
    # Always target the run's mandatory universe size (P2J-fix), not an ad-hoc context size.
    # Exclude tokenized commodities/fiat and recently-listed (non-established) symbols; "now" is the
    # run's end so the established-age filter is relative to the backtest window, not wall-clock.
    required = required_universe_size(run)
    selection = acq.select_symbols(discovery, size=required, start=start, now=end)
    passed = bool(selection["passed"])
    selected = _as_str_list(selection["selected"]) if passed else []
    rotation_summary: dict[str, object] = {}
    artifacts: dict[str, str] = {}
    # Monthly rotation: freeze the universe across runs, rotating the bottom 5 once per month.
    if ctx.universe_rotation_enabled and passed and end is not None:
        selected, rotation_summary, rot_artifacts = _apply_universe_rotation(
            ctx, run, selected, _as_str_list(selection.get("eligible_ranked")),
            size=required, now=end,
        )
        selection["selected_after_rotation"] = selected
        artifacts.update(rot_artifacts)
    prog(80, "writing selected_symbols_50")
    artifacts["selected_symbols_50"] = _write_json(ctx, run, "selected_symbols_50.json", selection)
    prog(100, "done")
    excluded = selection.get("excluded_listed_after_start") or []
    if excluded:
        logger.info(
            "symbol_selection_excluded_recent_listings",
            run_id=run.run_id, excluded_count=len(excluded) if isinstance(excluded, list) else 0,
            history_start=selection.get("history_start"),
        )
    return StepResult(
        passed=passed,
        summary={
            "selected_count": len(selected) if passed else selection["selected_count"],
            "includes_btc": "BTCUSDT" in selected if passed else selection.get("includes_btc"),
            "includes_eth": "ETHUSDT" in selected if passed else selection.get("includes_eth"),
            "excluded_listed_after_start": len(excluded) if isinstance(excluded, list) else 0,
            "reason": selection.get("reason"),
            **rotation_summary,
        },
        artifacts=artifacts,
        selected_symbols=selected,
        error=None if passed else str(selection.get("reason")),
    )


def _apply_universe_rotation(
    ctx: StepContext,
    run: WorkflowRun,
    fresh_top: list[str],
    pool: list[str],
    *,
    size: int,
    now: datetime,
) -> tuple[list[str], dict[str, object], dict[str, str]]:
    """Seed/carry/rotate the frozen canonical universe; persist state + a rotation artifact.

    Returns ``(symbols_to_use, summary_fields, artifacts)``. On the first run this just freezes the
    fresh top-N; later runs carry it forward, rotating the bottom 5 once a month (see
    :func:`universe_state.advance`).
    """
    path = universe_state.state_path(ctx.artifacts_dir)
    prior = universe_state.load_state(path)
    result = universe_state.advance(prior, fresh_top, pool, now=now, size=size)
    universe_state.save_state(path, result.state)
    summary: dict[str, object] = {
        "rotation_enabled": True,
        "rotation_seeded": result.seeded,
        "rotation_count": result.state.rotations,
    }
    artifacts: dict[str, str] = {}
    if result.decision is not None:
        summary["rotation_performed"] = result.decision.performed
        summary["rotation_removed"] = result.decision.removed
        summary["rotation_added"] = result.decision.added
        artifacts["universe_rotation"] = _write_json(
            ctx, run, "universe_rotation.json", result.decision.to_dict()
        )
        logger.info(
            "universe_rotation_applied", run_id=run.run_id,
            removed=result.decision.removed, added=result.decision.added,
            reason=result.decision.reason,
        )
    return result.symbols, summary, artifacts


def _record_universe_activity(
    ctx: StepContext, run: WorkflowRun, sink: ListCandidateSink, executed_ids: set[str]
) -> None:
    """Persist per-symbol activity (liquidity + executed-trade count + net R) into the state."""
    path = universe_state.state_path(ctx.artifacts_dir)
    state = universe_state.load_state(path)
    if state is None:  # no frozen universe yet (rotation seeds on the first SYMBOL_SELECTION)
        return
    liquidity = _liquidity_by_symbol(ctx, run)
    symbol_by_id = {c.candidate_id: c.symbol for c in sink.recorded}
    trades: Counter[str] = Counter()
    net_r: dict[str, float] = {}
    for cid in executed_ids:
        sym = symbol_by_id.get(cid)
        outcome = sink.outcomes.get(cid)
        if sym is None or outcome is None:
            continue
        trades[sym] += 1
        net_r[sym] = net_r.get(sym, 0.0) + float(outcome.realized_R)
    activity = [
        SymbolActivity(
            symbol=sym,
            liquidity_score=liquidity.get(sym, 0.0),
            trade_count=trades.get(sym, 0),
            net_r=net_r.get(sym, 0.0),
        )
        for sym in state.symbols
    ]
    updated = universe_state.record_activity(state, activity, updated_at=run.updated_at)
    universe_state.save_state(path, updated)


def _liquidity_by_symbol(ctx: StepContext, run: WorkflowRun) -> dict[str, float]:
    """Per-symbol liquidity_score from the versioned-universe artifact (0.0 if unavailable)."""
    try:
        versioned = _read_artifact(ctx, run, "universe_50_versioned.json")
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    components = versioned.get("liquidity_score_components")
    if not isinstance(components, dict):
        return {}
    out: dict[str, float] = {}
    for sym, comp in components.items():
        if isinstance(comp, dict):
            out[str(sym)] = float(comp.get("liquidity_score", 0.0))
    return out


def step_historical_download(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(5, "loading selected symbols")
    selection = _read_artifact(ctx, run, "selected_symbols_50.json")
    symbols = _as_str_list(selection["selected"])
    # A historical download must have an explicit, >= 30-day range (P2J-fix).
    start, end = _run_dates(run)
    if start is None or end is None:
        return StepResult(passed=False, error="date_range_required")
    if (end - start).days < ctx.min_download_days:
        return StepResult(passed=False, error="date_range_less_than_30_days")

    out_dir = _historical_dir(ctx)
    client = _market_client(ctx, run)
    if client is None:
        if not ctx.allow_synthetic_download:
            # Real dashboard runs must use public market data; never fabricate synthetic evidence.
            return StepResult(
                passed=False, error="public_market_client_unavailable",
                summary={"reason": "no public market client and synthetic download disabled"},
            )
        report = _synthetic_download(symbols, out_dir, ctx, prog)
    else:
        cfg = acq.DownloadConfig(
            start=start, end=end,
            request_delay_seconds=ctx.download_request_delay_seconds,
        )
        report = acq.download_1m(
            client, symbols, out_dir, cfg,  # type: ignore[arg-type]
            progress=lambda pct, msg: prog(pct, msg),
        ).to_dict()
    prog(100, "writing completion report")
    name = _write_json(ctx, run, "historical_download_report.json", report)
    failed = report["failed_symbols"]
    reasons = _failed_download_reasons(report)
    if failed:
        logger.warning(
            "historical_download_failed",
            run_id=run.run_id, downloaded=report["downloaded_symbols"],
            failed_count=len(failed) if isinstance(failed, list) else failed,
            failed_reasons=reasons, report=f"{run.run_id}/historical_download_report.json",
        )
    else:
        logger.info(
            "historical_download_complete",
            run_id=run.run_id, downloaded=report["downloaded_symbols"], symbols=len(symbols),
        )
    return StepResult(
        passed=not failed and bool(symbols),
        summary={
            "downloaded_symbols": report["downloaded_symbols"],
            "failed_symbols": failed,
            "failed_reasons": reasons,
        },
        artifacts={"historical_download_report": name},
        # Surface *why* each symbol failed (the per-symbol reason), not just the symbol list, so the
        # job error_message is self-explanatory without opening the report artifact.
        error=None if not failed else f"download_failed: {reasons}",
    )


def _failed_download_reasons(report: dict[str, object]) -> dict[str, str]:
    """Map each failed symbol to its per-symbol failure reason from the download report."""
    per = report.get("per_symbol")
    if not isinstance(per, list):
        return {}
    out: dict[str, str] = {}
    for row in per:
        if isinstance(row, dict) and row.get("status") == "failed":
            out[str(row.get("symbol"))] = str(row.get("reason") or "unknown")
    return out


def _synthetic_download(
    symbols: list[str], out_dir: Path, ctx: StepContext, prog: Progress
) -> dict[str, object]:
    """Offline download path (no public client): write deterministic synthetic 1m CSVs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    drifts = [0.0008, 0.0002, 0.0, -0.0002, -0.0006, 0.0005, -0.0003]
    per: list[dict[str, object]] = []
    n = len(symbols)
    for idx, symbol in enumerate(symbols):
        prog(10 + int((idx / max(1, n)) * 85), f"Downloading {symbol} {idx + 1}/{n}")
        klines = acq.synthetic_1m(symbol, ctx.synthetic_bars, drifts[idx % len(drifts)], _T0)
        acq._write_csv(out_dir / acq.historical_filename(symbol), klines)
        per.append({"symbol": symbol, "rows_written": len(klines), "status": "downloaded"})
    return {
        "out_dir": str(out_dir), "requested_start": None, "requested_end": None,
        "downloaded_symbols": len(symbols), "failed_symbols": [], "per_symbol": per,
        "source": "synthetic_offline",
    }


def step_download_validation(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(40, "loading selected symbols")
    selection = _read_artifact(ctx, run, "selected_symbols_50.json")
    symbols = _as_str_list(selection["selected"])
    start, end = _run_dates(run)
    prog(70, "validating downloaded files")
    # Offline/synthetic downloads are not real evidence -> integrity only, not full-range coverage.
    report = acq.validate_download(
        _historical_dir(ctx), symbols, start=start, end=end,
        require_range_coverage=not ctx.allow_synthetic_download,
    )
    name = _write_json(ctx, run, "download_validation_report.json", report)
    prog(100, "done")
    return StepResult(
        passed=bool(report["passed"]),
        summary={
            "validated_symbols": report["validated_symbols"],
            "failing_symbols": report["failing_symbols"],
        },
        artifacts={"download_validation_report": name},
        gate_results={"download_validation_passed": bool(report["passed"])},
        error=None if report["passed"] else "download_validation_failed",
    )


# ------------------------------------------------------------------- steps
def step_data_validation(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(10, "loading downloaded CSV files")
    # The selected universe must be exactly run.universe_size (P2J-fix), and every one of those
    # symbols must be eligible - never pass with fewer.
    required = required_universe_size(run)
    not_50 = require_selected_symbols_50(run)
    if not_50 is not None:
        return StepResult(
            passed=False, error=not_50,
            summary={"selected_symbols": len(run.selected_symbols), "required_symbols": required},
        )
    data_dir = effective_historical_data_path(run, ctx)
    symbols = _required_symbols(run)
    if data_dir is None:
        return StepResult(
            passed=False, error="no_selected_universe_or_data_source",
            summary={"eligible_symbols": 0, "required_symbols": required},
        )
    # Stream per symbol (bounded memory) + heartbeat per symbol: load_directory held all 50 symbols'
    # candle lists at once (~100M Klines -> swap/hours; stale heartbeat = "not detected").
    n = max(1, len(symbols))
    quality = load_quality(
        data_dir, symbols, start=None, end=None,
        on_symbol=lambda i, s: prog(10 + int(80 * i / n), f"validating {s} ({i}/{n})"),
    )
    prog(92, "aggregating data quality")
    report = aggregate_quality(quality)
    eligible = int(report["eligible_symbols"])  # type: ignore[call-overload]
    quality_ok = not report.get("symbols_with_invalid_rows")
    passed = eligible >= required and quality_ok
    prog(96, "writing historical_quality_report")
    name = _write_json(ctx, run, "historical_quality_report.json", report)
    prog(100, "done")
    error = None
    if not passed:
        error = (
            "eligible_symbols_below_50" if eligible < required
            else "historical_data_quality_failed"
        )
    return StepResult(
        passed=passed,
        summary={
            "eligible_symbols": eligible,
            "required_symbols": required,
            "historical_data_quality_passed": quality_ok,
        },
        artifacts={"historical_quality_report": name},
        gate_results={
            "historical_data_quality_passed": quality_ok,
            "eligible_symbols": eligible,
        },
        error=error,
    )


def step_universe_selection(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(30, "loading quality report")
    required = required_universe_size(run)
    not_50 = require_selected_symbols_50(run)
    if not_50 is not None:
        return StepResult(
            passed=False, error=not_50,
            summary={"selected_symbols": len(run.selected_symbols), "required": required},
        )
    data_dir = effective_historical_data_path(run, ctx)
    symbols = _required_symbols(run)
    # Stream per symbol: compute quality + liquidity for each, dropping its candles before the next,
    # so peak memory is one symbol (load_directory held all 50 candle lists at once -> swap/hours).
    quality_by_symbol, liquidities = _stream_quality_and_liquidity(run, data_dir, symbols, prog)
    prog(88, "selecting 50 symbols")
    selection = build_universe(quality_by_symbol, size=required)
    selected = selection.selected
    # Must output exactly run.universe_size; quality-filtering away any symbol is a failure.
    passed = len(selected) == required
    payload = {"selected": selected, "selected_universe_size": len(selected), "required": required}
    name = _write_json(ctx, run, "universe_50.json", payload)
    # P2K: also build the stable, versioned universe (test_24h / research_30d / stable_90d) so demo/
    # live readiness can be reasoned about. Lookback from the run's window drives the tier.
    prog(94, "building versioned universe")
    versioned = _build_versioned_universe(run, liquidities, size=required)
    vname = _write_json(ctx, run, "universe_50_versioned.json", versioned.to_dict())
    gate = evaluate_universe_gate(versioned, required_size=required)
    gname = _write_json(ctx, run, "universe_gate_report.json", gate.to_dict())
    prog(100, "done")
    return StepResult(
        passed=passed,
        summary={
            "selected_universe_size": len(selected), "required": required,
            "universe_source": versioned.source,
            "is_demo_live_eligible": versioned.is_demo_live_eligible,
            "universe_gate_passed": gate.passed,
        },
        artifacts={
            "universe_50": name, "universe_50_versioned": vname, "universe_gate_report": gname,
        },
        gate_results={
            "selected_universe_size": len(selected),
            "universe_source": versioned.source,
            "universe_is_demo_live_eligible": versioned.is_demo_live_eligible,
            "universe_gate_passed": gate.passed,
            "demo_universe_ready": gate.demo_universe_ready,
        },
        selected_symbols=selected if passed else [],
        error=None if passed else "selected_universe_size_below_50",
    )


def _universe_lookback_days(run: WorkflowRun) -> int:
    start, end = _run_dates(run)
    return (end - start).days if start is not None and end is not None else 0


def _stream_quality_and_liquidity(
    run: WorkflowRun,
    data_dir: Path | None,
    symbols: Sequence[str],
    prog: Progress,
) -> tuple[dict[str, SymbolDataQuality], list[SymbolLiquidity]]:
    """Per-symbol quality + 90d liquidity in ONE streaming pass, dropping candles each iteration.

    Returns ``({symbol: SymbolDataQuality}, [SymbolLiquidity, ...])``. Bounds peak memory to one
    symbol's candles and reports per-symbol progress (heartbeat) — unlike loading the whole universe
    at once, which swaps for hours and looks like a hung worker on a multi-year, 50-symbol dataset.
    """
    quality_by_symbol: dict[str, SymbolDataQuality] = {}
    liquidities: list[SymbolLiquidity] = []
    if data_dir is None:
        return quality_by_symbol, liquidities
    lookback_days = max(1, _universe_lookback_days(run))
    n = max(1, len(symbols))
    for i, symbol in enumerate(symbols, start=1):
        path = resolve_csv_path(data_dir, symbol)
        if path is None:
            quality_by_symbol[symbol] = missing_symbol_quality(symbol)
        else:
            res = load_symbol_csv(path, symbol)  # released (with its candles) at end of the loop
            quality_by_symbol[symbol] = res.quality
            if res.candles:
                liquidities.append(
                    liquidity_from_candles(symbol, res.candles, lookback_days=lookback_days)
                )
        prog(10 + int(78 * i / n), f"loading {symbol} ({i}/{n})")
    return quality_by_symbol, liquidities


def _build_versioned_universe(
    run: WorkflowRun, liquidity: Sequence[SymbolLiquidity], *, size: int
) -> UniverseVersion:
    """Build the P2K versioned universe from pre-computed per-symbol liquidity + the window."""
    lookback_days = _universe_lookback_days(run)
    tier = (
        UniverseTier.stable_90d if lookback_days >= DEMO_LIVE_MIN_LOOKBACK_DAYS
        else UniverseTier.research_30d if lookback_days >= 30
        else UniverseTier.test_24h
    )
    return build_versioned_universe(
        list(liquidity), size=size, tier=tier, lookback_days=lookback_days or None,
        universe_id=f"{run.run_id}:{tier.value}",
    )


def _stream_timeframe_quality(
    data_dir: Path | None, symbols: Sequence[str], prog: Progress
) -> tuple[dict[str, object], int]:
    """Per-symbol 5m/15m/1h/4h quality WITHOUT holding the whole universe in memory.

    ``timeframe_data_quality`` is per-symbol (no cross-sectional dependency), so build ONE symbol's
    frames at a time, take its quality contribution, and drop it before the next. Peak memory is a
    single symbol, not all 50 (the all-symbols ``build_timeframes`` OOMs at multi-year x 50), and it
    reports progress per symbol so the worker heartbeats. Returns the quality dict + built count.
    """
    sufficient: list[str] = []
    blocked: list[str] = []
    missing = {"5m": 0, "15m": 0, "1h": 0, "4h": 0}
    warmup_minimums: dict[str, object] = {}
    built = 0
    n = max(1, len(symbols))
    for i, sym in enumerate(symbols, start=1):
        path = resolve_csv_path(data_dir, sym) if data_dir is not None else None
        if path is not None:
            res = load_symbol_csv(path, sym)  # released (with its candles + frames) each loop
            if res.candles:
                built += 1
                tq = timeframe_data_quality(build_timeframes({sym: res.candles}))
                sufficient.extend(_as_str_list(tq["symbols_with_sufficient_warmup"]))
                blocked.extend(_as_str_list(tq["symbols_blocked_by_insufficient_history"]))
                for tf in missing:
                    missing[tf] += int(tq[f"missing_{tf}_buckets"])  # type: ignore[call-overload]
                wm = tq.get("warmup_minimums")
                if not warmup_minimums and isinstance(wm, dict):
                    warmup_minimums = wm  # the same constants for every symbol; capture once
        prog(12 + int(82 * i / n), f"building {sym} ({i}/{n})")
    quality: dict[str, object] = {
        "symbols_with_sufficient_warmup": sorted(sufficient),
        "symbols_blocked_by_insufficient_history": sorted(blocked),
        "warmup_minimums": warmup_minimums,
        "missing_5m_buckets": missing["5m"], "missing_15m_buckets": missing["15m"],
        "missing_1h_buckets": missing["1h"], "missing_4h_buckets": missing["4h"],
    }
    return quality, built


def step_multi_timeframe_build(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(8, "loading universe")
    required = required_universe_size(run)
    not_50 = require_selected_symbols_50(run)
    if not_50 is not None:
        return StepResult(passed=False, error=not_50, summary={"required": required})
    # Stream per symbol (bounded memory + per-symbol heartbeat): load_directory + build_timeframes
    # over all 50 multi-year symbols at once exhausts memory (OrbStack OOM) and never heartbeats.
    data_dir = effective_historical_data_path(run, ctx)
    symbols = _required_symbols(run)[: run.universe_size]
    quality, built = _stream_timeframe_quality(data_dir, symbols, prog)
    warmed = quality["symbols_with_sufficient_warmup"]
    n_warmed = len(warmed)  # type: ignore[arg-type]
    # Every selected symbol must build and have sufficient warmup across 5m/15m/1h/4h.
    tf_passed = required > 0 and built == required and n_warmed == required
    name = _write_json(ctx, run, "timeframe_quality_report.json", quality)
    prog(100, "done")
    return StepResult(
        passed=tf_passed,
        summary={
            "symbols_built": built,
            "warmed": n_warmed,
            "required": required,
            "timeframe_data_quality_passed": tf_passed,
        },
        artifacts={"timeframe_quality_report": name},
        gate_results={"timeframe_data_quality_passed": tf_passed},
        error=None if tf_passed else "timeframe_warmup_below_50",
    )


# --------------------------------------------------------------- streaming replay (memory-bounded)
# CANDIDATE_GENERATION processes the cross-sectional replay in contiguous TIME CHUNKS so a
# multi-year x 50-symbol run never holds all ~100M candles in memory at once. Each chunk loads only
# its own window + a warmup tail (regime/alpha indicators warm at the active boundary) + a forward
# tail (so every active candidate can still be labelled on its forward candles). Candidates are kept
# only for the chunk's ACTIVE window, so the active windows partition the run and no decision time
# is processed twice. Regime hysteresis/dwell resets per chunk and re-warms over the overlap, so
# boundary candidates are near-identical to a single continuous run (a small, documented
# approximation that buys bounded memory). A run that fits in one chunk (or has no explicit dates,
# e.g. offline tests) takes the single full-load path and is byte-for-byte the old behaviour.
_CHUNK_WARMUP_DAYS = 14  # warm regime (15m/1h/4h) + alpha lookbacks before each active window
_CHUNK_FORWARD_DAYS = 1  # forward candles for labelling (>= LABEL_MAX_HOLDING_BARS = 288 1m bars)


@dataclass(frozen=True)
class _Chunk:
    active_start: datetime
    active_end: datetime
    load_start: datetime
    load_end: datetime
    full: bool  # single full-load chunk: load everything, keep every candidate (legacy path)


@dataclass
class _GenResult:
    sink: ListCandidateSink
    executed_ids: set[str]
    efficiency: dict[str, float]
    eq_records: list[CandidateRecord]
    run_result: PortfolioRunResult
    n_symbols: int
    date_range_days: float
    tf_quality: dict[str, object]


def _plan_chunks(run: WorkflowRun, ctx: StepContext) -> list[_Chunk]:
    """Partition the run window into active chunks (each with warmup + forward load overlap).

    Single full chunk when there are no explicit dates or the window already fits in one chunk.
    """
    start, end = _run_dates(run)
    sentinel = _Chunk(
        active_start=datetime.min.replace(tzinfo=UTC), active_end=datetime.max.replace(tzinfo=UTC),
        load_start=datetime.min.replace(tzinfo=UTC), load_end=datetime.max.replace(tzinfo=UTC),
        full=True,
    )
    if start is None or end is None or ctx.candidate_chunk_days <= 0:
        return [sentinel]
    if (end - start).days <= ctx.candidate_chunk_days:
        return [sentinel]
    chunks: list[_Chunk] = []
    step = timedelta(days=ctx.candidate_chunk_days)
    cur = start
    while cur <= end:
        active_end = min(end, cur + step - timedelta(minutes=1))
        chunks.append(
            _Chunk(
                active_start=cur, active_end=active_end,
                load_start=cur - timedelta(days=_CHUNK_WARMUP_DAYS),
                load_end=active_end + timedelta(days=_CHUNK_FORWARD_DAYS),
                full=False,
            )
        )
        cur = active_end + timedelta(minutes=1)
    return chunks


class _WindowedUniverse:
    """Per-symbol streaming readers + rolling buffers: read each CSV exactly once across ordered
    chunks, holding only the current load window. ``load_start`` / ``load_end`` must be
    non-decreasing across calls (the plan guarantees it) so the front trim keeps each future tail.
    """

    def __init__(self, data_dir: Path, symbols: Sequence[str]) -> None:
        self._streams: dict[str, Iterator[Kline]] = {}
        self._buf: dict[str, list[Kline]] = {}
        self._ahead: dict[str, Kline | None] = {}  # first candle past the last load_end (lookahead)
        for s in symbols:
            path = resolve_csv_path(data_dir, s)
            if path is None:
                continue
            it = iter_klines(path, s)
            self._streams[s] = it
            self._buf[s] = []
            self._ahead[s] = next(it, None)

    def load(self, load_start: datetime, load_end: datetime) -> dict[str, list[Kline]]:
        out: dict[str, list[Kline]] = {}
        for s, it in self._streams.items():
            buf = self._buf[s]
            cut = 0
            while cut < len(buf) and buf[cut].open_time < load_start:
                cut += 1
            if cut:
                del buf[:cut]
            ahead = self._ahead[s]
            while ahead is not None and ahead.open_time <= load_end:
                buf.append(ahead)
                ahead = next(it, None)
            self._ahead[s] = ahead
            if buf:
                out[s] = list(buf)  # copy so the runner can't mutate the rolling buffer
        return out


def _subsink(
    candidates: Sequence[CandidateSignal], outcomes: Mapping[str, object]
) -> ListCandidateSink:
    """A sink holding only ``candidates`` + their executed outcomes (the independent labeller fills
    the rest), so labelling/entry-quality/efficiency run on the chunk's ACTIVE candidates only."""
    sub = ListCandidateSink()
    for c in candidates:
        sub.record(c)
        outcome = outcomes.get(c.candidate_id)
        if outcome is not None:
            sub.update_outcome(c.candidate_id, outcome)  # type: ignore[arg-type]
    return sub


def _generate_candidates(
    run: WorkflowRun, ctx: StepContext, prog: Progress, symbols: list[str]
) -> _GenResult:
    """Stream the replay chunk by chunk, accumulating one global candidate dataset (bounded mem)."""
    chunks = _plan_chunks(run, ctx)
    windowed = not (len(chunks) == 1 and chunks[0].full)
    data_dir = effective_historical_data_path(run, ctx)
    universe = _WindowedUniverse(data_dir, symbols) if windowed and data_dir else None

    sink = ListCandidateSink()
    executed_ids: set[str] = set()
    efficiency: dict[str, float] = {}
    eq_records: list[CandidateRecord] = []
    trades: list[BacktestTrade] = []
    closed = breakeven = bars = 0
    realized = D("0")
    tf_sufficient: set[str] = set()
    tf_seen: set[str] = set()
    missing = {"5m": 0, "15m": 0, "1h": 0, "4h": 0}
    dmin: datetime | None = None
    dmax: datetime | None = None
    n = len(chunks)

    for ci, chunk in enumerate(chunks):
        base = 12 + int(80 * ci / n)
        span = max(1, 80 // n)
        prog(base, f"chunk {ci + 1}/{n}: loading candles")
        window = (
            _load_candles(run, ctx) if chunk.full
            else (universe.load(chunk.load_start, chunk.load_end) if universe else {})
        )
        if not window:
            continue
        for cs in window.values():
            if cs:
                dmin = cs[0].open_time if dmin is None else min(dmin, cs[0].open_time)
                dmax = cs[-1].open_time if dmax is None else max(dmax, cs[-1].open_time)

        chunk_sink = ListCandidateSink()
        runner = PortfolioPaperRunner(
            manager=build_research_manager(list(window)),
            strategies={s: _WarmupOnly() for s in window},
            trading_mode=TradingMode.backtest, candidate_sink=chunk_sink,
            market_context_symbols=(), regime_router=RegimeRouterV2(),
            alpha_modules=PRODUCTION_MODULES,
        )
        # base/span/ci are bound for this iteration only - the callback is consumed synchronously by
        # run_multi_timeframe below, so a plain closure (no default-arg capture) is correct.
        def _chunk_progress(frac: float, base: int = base, span: int = span, ci: int = ci) -> None:
            prog(base + int(frac * span), f"chunk {ci + 1}/{n}: generating candidates")

        rr = runner.run_multi_timeframe(window, progress_cb=_chunk_progress)
        chunk_executed = set(chunk_sink.outcomes)
        if chunk.full:
            active = list(chunk_sink.recorded)
            active_trades = list(rr.trades)
        else:
            active = [
                c for c in chunk_sink.recorded
                if chunk.active_start <= c.timestamp <= chunk.active_end
            ]
            active_trades = [
                t for t in rr.trades if chunk.active_start <= t.entry_time <= chunk.active_end
            ]
        sub = _subsink(active, chunk_sink.outcomes)
        _label_all_candidates(sub, window)
        efficiency.update(_directional_efficiency_by_candidate(sub, window))
        eq_records.extend(_entry_quality_records(sub, window))

        tq = timeframe_data_quality(build_timeframes(window))
        tf_seen.update(window)
        tf_sufficient.update(_as_str_list(tq["symbols_with_sufficient_warmup"]))
        for tf in missing:
            missing[tf] += int(tq[f"missing_{tf}_buckets"])  # type: ignore[call-overload]

        for c in sub.recorded:
            sink.record(c)
            outcome = sub.outcomes.get(c.candidate_id)
            if outcome is not None:
                sink.update_outcome(c.candidate_id, outcome)
        executed_ids |= {c.candidate_id for c in active if c.candidate_id in chunk_executed}
        trades.extend(active_trades)
        realized += sum((t.net_pnl for t in active_trades), D("0"))
        closed += len(active_trades)
        breakeven += rr.breakeven_moves
        bars += rr.bars
        del window, chunk_sink, runner

    agg = PortfolioRunResult(
        symbols=symbols, starting_equity=D("100"), ending_equity=D("100") + realized,
        realized_pnl=realized, closed=closed, breakeven_moves=breakeven, bars=bars, trades=trades,
    )
    tf_quality = {
        "symbols_with_sufficient_warmup": sorted(tf_sufficient),
        "symbols_blocked_by_insufficient_history": sorted(tf_seen - tf_sufficient),
        "missing_5m_buckets": missing["5m"], "missing_15m_buckets": missing["15m"],
        "missing_1h_buckets": missing["1h"], "missing_4h_buckets": missing["4h"],
    }
    date_range_days = (dmax - dmin).total_seconds() / 86400.0 if dmin and dmax else 0.0
    return _GenResult(
        sink=sink, executed_ids=executed_ids, efficiency=efficiency, eq_records=eq_records,
        run_result=agg, n_symbols=len(symbols), date_range_days=date_range_days,
        tf_quality=tf_quality,
    )


def step_candidate_generation(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(8, "loading universe")
    required = required_universe_size(run)
    not_50 = require_selected_symbols_50(run)
    if not_50 is not None:
        return StepResult(passed=False, error=not_50, summary={"required": required})
    symbols = _required_symbols(run)[: run.universe_size]
    data_dir = effective_historical_data_path(run, ctx)
    available = [s for s in symbols if data_dir and resolve_csv_path(data_dir, s) is not None]
    if len(available) != required:
        # Never generate a candidate dataset from an incomplete (non-50) universe.
        return StepResult(
            passed=False, error="candidate_generation_requires_50_symbols",
            summary={"symbols_loaded": len(available), "required": required},
        )

    # Stream the cross-sectional replay in time chunks (bounded memory). For each chunk: generate,
    # keep the active-window candidates, then independently label them on their own forward candles.
    gen = _generate_candidates(run, ctx, prog, available)
    sink = gen.sink
    executed_ids = gen.executed_ids

    prog(93, "computing entry-quality breakdown (per module/regime)")
    entry_quality = entry_quality_breakdown(gen.eq_records)
    trade_metrics = _trade_metrics_report(sink, executed_ids)

    prog(95, "writing candidate_events.csv")
    run_dir = ctx.artifacts_dir / run.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    _export_csv(sink, run_dir / "candidate_events.csv", directional_efficiency=gen.efficiency)
    report = _build_report(
        run, sink, n_symbols=gen.n_symbols, date_range_days=gen.date_range_days,
        tf_quality=gen.tf_quality, run_result=gen.run_result, executed_ids=executed_ids,
    )
    _write_json(ctx, run, _REPORT_FILE, report)
    eq_name = _write_json(ctx, run, "entry_quality_report.json", entry_quality)
    tm_name = _write_json(ctx, run, "trade_metrics_report.json", trade_metrics)
    # Feed per-symbol activity back into the canonical universe state so the NEXT run's monthly
    # rotation ranks removals on real evidence (liquidity + trades + realised R).
    if ctx.universe_rotation_enabled:
        _record_universe_activity(ctx, run, sink, executed_ids)
    prog(100, "done")
    executed_overall = _executed_overall(trade_metrics)
    return StepResult(
        passed=bool(sink.recorded),
        summary={
            "total_candidates": report["total_candidates"],
            "executed_selected_candidates": report["executed_selected_candidates"],
            "executed_win_rate": executed_overall.get("win_rate"),
            "executed_expectancy_r": executed_overall.get("expectancy_r"),
            "executed_profit_factor": executed_overall.get("profit_factor"),
        },
        artifacts={
            "candidate_events": "candidate_events.csv", "entry_quality_report": eq_name,
            "trade_metrics_report": tm_name,
        },
    )


def _executed_overall(trade_metrics: dict[str, object]) -> dict[str, object]:
    executed = trade_metrics.get("executed")
    overall = executed.get("overall") if isinstance(executed, dict) else None
    return overall if isinstance(overall, dict) else {}


def _runtime_category(symbols: int, days: float) -> str:
    """Bucket a candidate-generation run by size (CLAUDE.md P2F §7 rules)."""
    if symbols >= 50 and days > 90:
        return "very_large"
    if symbols >= 31 and days >= 30:
        return "large"
    if symbols >= 10 or days >= 7:
        return "medium"
    return "small"


def _artifact_size_category(decision_bars: int) -> str:
    if decision_bars >= 200_000:
        return "very_large"
    if decision_bars >= 20_000:
        return "large"
    if decision_bars >= 2_000:
        return "medium"
    return "small"


# 1m rows a symbol needs for full warmup across 5m/15m/1h/4h (the 4h minimum is binding).
_WARMUP_MIN_1M_ROWS = max(
    MIN_5M_BARS * 5, MIN_15M_BARS * 15, MIN_1H_BARS * 60, MIN_4H_BARS * 240
)


def _count_csv_rows(path: Path) -> int:
    """Cheap streaming row count (excludes the header) — O(1) memory, counts newlines in binary."""
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            total += chunk.count(b"\n")
    return max(0, total - 1)


def dry_run_candidate_generation(run: WorkflowRun, ctx: StepContext) -> dict[str, object]:
    """Estimate the candidate-generation workload without writing the dataset (P2E §8 / P2F §7).

    Validates the selected universe and estimates the number of 5m decision bars, complexity,
    runtime + artifact-size category from cheap streamed row counts (no candle/frame load) - so a
    long run is never launched blindly. Writes only a small estimate artifact; never the large
    ``candidate_events.csv``/report.
    """
    not_50 = require_selected_symbols_50(run)
    if not_50 is not None:
        return {"dry_run": True, "blocked": not_50, "required": required_universe_size(run)}
    # Estimate from cheap per-symbol row counts (streamed in binary chunks, O(1) memory) + the
    # requested window. NEVER load candles/frames: the old _load_candles + build_timeframes over all
    # 50 multi-year symbols is exactly the OOM this pre-flight is supposed to warn about.
    data_dir = effective_historical_data_path(run, ctx)
    selected = _required_symbols(run)[: run.universe_size]
    rows_1m = 0
    n_symbols = 0
    warm = 0
    for sym in selected:
        path = resolve_csv_path(data_dir, sym) if data_dir is not None else None
        if path is None:
            continue
        n = _count_csv_rows(path)
        if n <= 0:
            continue
        n_symbols += 1
        rows_1m += n
        if n >= _WARMUP_MIN_1M_ROWS:
            warm += 1
    decision_bars = rows_1m // 5  # ~5m decision bars from 1m rows
    start, end = _run_dates(run)
    days = (
        (end - start).total_seconds() / 86400.0
        if start is not None and end is not None
        else rows_1m / (1440.0 * max(1, n_symbols))
    )
    runtime = _runtime_category(n_symbols, days)
    artifact_size = _artifact_size_category(decision_bars)
    large = runtime in ("large", "very_large")
    recommended = (
        "Very large run - prefer a shorter date range or run off-hours with a worker supervised."
        if runtime == "very_large"
        else "Large run - ensure a worker is running and monitor progress."
        if runtime == "large"
        else "Safe to run candidate generation."
    )
    estimate = {
        "dry_run": True,
        "estimated_symbols": n_symbols,
        "symbols_with_warmup": warm,
        "estimated_1m_rows": rows_1m,
        "estimated_5m_decision_bars": decision_bars,
        "estimated_date_range_days": round(days, 2),
        "estimated_candidate_generation_complexity": decision_bars,
        "estimated_artifact_size_category": artifact_size,
        "expected_runtime_category": runtime,
        "risk_of_timeout_or_large_run": large,
        "recommended_action": recommended,
        "wrote_candidate_events": False,
        "note": "estimate only - no candidate_events.csv or dataset report written",
    }
    _write_json(ctx, run, "candidate_generation_dry_run.json", estimate)
    return estimate


def step_dataset_evidence_gate(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(50, "reading candidate dataset report")
    report = _read_report(ctx, run)
    labels = report["outcome_label_validation"]
    prog(90, "writing gate result")
    passed = bool(report["total_candidates"]) and bool(labels["label_leakage_check_passed"])  # type: ignore[index]
    gate = {
        "total_candidates": report["total_candidates"],
        "selected_candidates": report["selected_candidates"],
        "executed_selected_candidates": report["executed_selected_candidates"],
        "candidates_with_outcome_labels": report["candidates_with_outcome_labels"],
        "date_range_days": report["date_range_days"],
        "label_leakage_check_passed": labels["label_leakage_check_passed"],  # type: ignore[index]
    }
    prog(100, "done")
    return StepResult(
        passed=passed, summary=gate, artifacts={"candidate_dataset_report": _REPORT_FILE},
        gate_results=gate,
    )


def step_threshold_diagnostics(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(50, "reading candidate dataset report")
    report = _read_report(ctx, run)
    diagnostics = {
        "score_distribution": report["score_distribution"],
        "setup_quality_distribution": report["setup_quality_distribution"],
        "regime_confidence_distribution": report["regime_confidence_distribution"],
        "score_bucket_outcome_metrics": report["score_bucket_outcome_metrics"],
        "note": "diagnostic only - thresholds are NOT tuned on this",
    }
    prog(90, "writing threshold_diagnostics")
    name = _write_json(ctx, run, "threshold_diagnostics.json", diagnostics)
    prog(100, "done")
    return StepResult(
        passed=True, summary={"buckets": len(report["score_distribution"])},  # type: ignore[arg-type]
        artifacts={"threshold_diagnostics": name},
    )


def step_ml_readiness_gate(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    prog(50, "reading candidate dataset report")
    report = _read_report(ctx, run)
    readiness = report["ml_readiness"]
    prog(90, "writing ml_readiness_report")
    name = _write_json(ctx, run, "ml_readiness_report.json", readiness)
    # Persist Gate A (pre-ML evidence) as a standalone artifact from the accumulated evidence. By
    # this final implemented step, run.gate_results holds every earlier step's gate values.
    ga = gate_a_report(
        run.gate_results,
        created_at=datetime.now(UTC).isoformat(),
        source_artifacts=[
            "historical_quality_report.json", "universe_50.json",
            "timeframe_quality_report.json", "candidate_dataset_report.json",
        ],
    )
    ga_name = _write_json(ctx, run, "gate_a_report.json", ga)
    prog(100, "done")
    return StepResult(
        passed=True,  # the gate step itself ran; ml_ready (below) governs ML_TRAINING's lock
        summary={"ml_ready": readiness["ml_ready"], "ml_blockers": readiness["ml_blockers"]},  # type: ignore[index]
        artifacts={"ml_readiness_report": name, "gate_a_report": ga_name},
        gate_results={
            "ml_ready": readiness["ml_ready"],  # type: ignore[index]
            "ml_blockers": readiness["ml_blockers"],  # type: ignore[index]
            "gate_a_passed": ga["gate_a_passed"],
            "gate_a_blockers": ga["gate_a_blockers"],
        },
    )


ML_TRAIN_MIN_LABELED_ROWS = 300  # Gate A requires >= 300 executed/OOS; mirror it for training
_ML_WALK_FORWARD_TRAIN_FRACTION = 0.7
# The only columns the signal-quality + regime-confidence training reads; everything else in
# candidate_events.csv is dropped at load so a multi-year file fits in memory.
_NEEDED_ML_COLUMNS: frozenset[str] = frozenset(
    set(SIGNAL_QUALITY_FEATURES) | set(REGIME_CONFIDENCE_FEATURES)
    | {"timestamp", "outcome_R", "positive_R", "hit_stop_first", "directional_efficiency"}
)


def _load_ml_training_rows(csv_path: Path) -> list[dict[str, str]]:
    """Stream ``candidate_events.csv`` -> only label-bearing rows, projected to training columns.

    Keeps a row only if it carries ``outcome_R`` (signal-quality label) or
    ``directional_efficiency`` (overlay label) - a row with neither is never used by either
    walk-forward - and keeps only the columns the models read (bounds memory vs list(DictReader)).
    """
    needed = _NEEDED_ML_COLUMNS
    rows: list[dict[str, str]] = []
    with csv_path.open() as fh:
        for r in csv.DictReader(fh):
            if not (r.get("outcome_R") or r.get("directional_efficiency")):
                continue
            rows.append({k: v for k, v in r.items() if k in needed})
    return rows


def step_ml_training(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    """Train the offline ML signal-quality model on candidate snapshots (CLAUDE.md §12, R6).

    Gated (defence in depth; the workflow also locks this): runs only when Gate A passed AND the
    readiness gate reported ml_ready. Walk-forward by DECISION TIME (train earlier, validate later)
    with an embargo gap so a train candidate's outcome window can't bleed into validation, and pass
    only if the model's ml_score is monotone OOS - the top, middle and bottom score buckets' average
    realised R must be strictly ordered (CLAUDE.md §14). The model NEVER trades, nor bypasses the
    rules/risk gates.
    """
    prog(5, "checking ML gate")
    if not run.gate_results.get("gate_a_passed", False):
        return StepResult(passed=False, error="requires_gate_a_passed")
    if not run.gate_results.get("ml_ready", False):
        return StepResult(passed=False, error="requires_ml_ready_true")
    csv_path = ctx.artifacts_dir / run.run_id / "candidate_events.csv"
    if not csv_path.is_file():
        return StepResult(passed=False, error="candidate_events_csv_missing")

    prog(20, "loading labelled candidate snapshots")
    # Stream the (potentially huge: ~10M+ rows at 50x4yr) candidate CSV, keeping ONLY rows that
    # carry a usable label and ONLY the columns training reads - so memory is bounded to the label-
    # bearing, projected rows instead of every column of every candidate as a dict.
    rows = _load_ml_training_rows(csv_path)
    labelled = [r for r in rows if (r.get("outcome_R") or "") != ""]
    if len(labelled) < ML_TRAIN_MIN_LABELED_ROWS:
        return StepResult(
            passed=False, error="insufficient_labeled_rows",
            summary={"labeled_rows": len(labelled), "required": ML_TRAIN_MIN_LABELED_ROWS},
        )
    header = set(rows[0].keys()) if rows else set()
    features = tuple(f for f in SIGNAL_QUALITY_FEATURES if f in header)
    # Split by decision time (parsed, not string-sorted), then embargo the boundary: drop train rows
    # whose label horizon (LABEL_MAX_HOLDING_BARS) could overlap the validation period, so train and
    # validation outcomes are cleanly separated in time (no walk-forward leakage at the cut).
    labelled.sort(key=_row_decision_time)
    cut = int(len(labelled) * _ML_WALK_FORWARD_TRAIN_FRACTION)
    val_rows = labelled[cut:]
    embargo = timedelta(minutes=LABEL_MAX_HOLDING_BARS)
    val_start = _row_decision_time(val_rows[0]) if val_rows else None
    train_rows = [
        r for r in labelled[:cut]
        if val_start is None or _row_decision_time(r) <= val_start - embargo
    ]
    if len(train_rows) < 2 or len(val_rows) < 3:
        return StepResult(
            passed=False, error="insufficient_walk_forward_rows",
            summary={"n_train": len(train_rows), "n_validation": len(val_rows)},
        )

    prog(45, "training signal-quality model (walk-forward)")
    model = SignalQualityModel.train(train_rows, features=features)
    prog(80, "out-of-sample score-bucket evaluation")
    buckets = _ml_oos_buckets(model, val_rows)
    ordered = _buckets_monotone(buckets)

    run_dir = ctx.artifacts_dir / run.run_id
    model.save(run_dir / "signal_quality_model.pkl")

    prog(90, "training regime-confidence overlay (walk-forward)")
    overlay = _train_regime_confidence_overlay(rows, run_dir)

    report = {
        "model_version": MODEL_VERSION, "feature_set_version": FEATURE_SET_VERSION,
        "features_used": list(features), "labeled_rows": len(labelled),
        "n_train": len(train_rows), "n_validation": len(val_rows),
        "oos_score_buckets": buckets, "oos_score_buckets_ordered": ordered,
        "ml_never_trades": True, "ml_cannot_bypass_rules_gate": True,
        "regime_confidence_overlay": overlay,
    }
    name = _write_json(ctx, run, "ml_training_report.json", report)
    artifacts = {"ml_training_report": name, "signal_quality_model": "signal_quality_model.pkl"}
    if overlay["enabled"]:
        artifacts["regime_confidence_model"] = REGIME_CONFIDENCE_MODEL_FILE
    prog(100, "done")
    return StepResult(
        passed=ordered,
        summary={
            "n_train": len(train_rows), "n_validation": len(val_rows),
            "oos_score_buckets_ordered": ordered,
            "regime_confidence_overlay_enabled": overlay["enabled"],
            # The reason is present only when the overlay stayed disabled (e.g. too few labelled
            # rows / not calibrated), so the dashboard can show why at a glance.
            "regime_confidence_overlay_reason": overlay.get("reason"),
        },
        artifacts=artifacts,
        gate_results={
            "ml_trained": ordered, "ml_oos_score_buckets_ordered": ordered,
            "regime_confidence_overlay_enabled": overlay["enabled"],
        },
        error=None if ordered else "oos_score_buckets_not_ordered",
    )


# Min directional-efficiency-labelled rows to even attempt the overlay walk-forward (else disabled).
REGIME_CONFIDENCE_MIN_LABELED_ROWS = 300
REGIME_CONFIDENCE_MODEL_FILE = "regime_confidence_model.pkl"


def _train_regime_confidence_overlay(
    rows: list[dict[str, str]], run_dir: Path
) -> dict[str, object]:
    """Train + walk-forward-validate the regime-confidence overlay; enable only if calibrated (R7).

    The overlay (CLAUDE.md §10) regresses the deterministic router scores at decision time onto the
    forward ``directional_efficiency`` label, mapping the prediction to a bounded ±0.10 confidence
    nudge. Walk-forward by DECISION TIME (train earlier, validate later) with an embargo gap so a
    train row's forward-efficiency window cannot bleed into validation. It is enabled ONLY if its
    OOS predicted-adjustment buckets are strictly monotone in realised efficiency (high > mid > low)
    - i.e. the overlay's nudge tracks real forward efficiency out-of-sample. The model artifact is
    written ONLY when enabled, so artifact-presence == enabled and the overlay stays disabled by
    default (§10) until this walk-forward gate passes. The overlay never trades and can only move
    confidence by ±0.10; it cannot change the active regime or convert no-trade to tradeable.
    """
    labelled = [r for r in rows if (r.get("directional_efficiency") or "") != ""]
    disabled: dict[str, object] = {
        "enabled": False, "model_version": REGIME_CONFIDENCE_MODEL_VERSION,
    }
    if len(labelled) < REGIME_CONFIDENCE_MIN_LABELED_ROWS:
        return {**disabled, "reason": "insufficient_labeled_rows", "labeled_rows": len(labelled)}
    header = set(rows[0].keys()) if rows else set()
    features = tuple(f for f in REGIME_CONFIDENCE_FEATURES if f in header)
    if not features:
        return {**disabled, "reason": "no_overlay_features_in_dataset"}

    labelled.sort(key=_row_decision_time)
    cut = int(len(labelled) * _ML_WALK_FORWARD_TRAIN_FRACTION)
    val_rows = labelled[cut:]
    # Precise embargo: the label looks forward DIRECTIONAL_EFFICIENCY_HORIZON_5M closed 5m bars.
    embargo = timedelta(minutes=DIRECTIONAL_EFFICIENCY_HORIZON_5M * 5)
    val_start = _row_decision_time(val_rows[0]) if val_rows else None
    train_rows = [
        r for r in labelled[:cut]
        if val_start is None or _row_decision_time(r) <= val_start - embargo
    ]
    if len(train_rows) < 2 or len(val_rows) < 3:
        return {
            **disabled, "reason": "insufficient_walk_forward_rows",
            "n_train": len(train_rows), "n_validation": len(val_rows),
        }

    model = RegimeConfidenceModel.train(train_rows, features=features)
    buckets = _rc_oos_buckets(model, val_rows)
    ordered = _buckets_monotone(buckets)
    if ordered:
        model.save(run_dir / REGIME_CONFIDENCE_MODEL_FILE)
    return {
        "enabled": ordered, "model_version": REGIME_CONFIDENCE_MODEL_VERSION,
        "features_used": list(features), "labeled_rows": len(labelled),
        "n_train": len(train_rows), "n_validation": len(val_rows),
        "oos_efficiency_buckets": buckets, "oos_efficiency_buckets_ordered": ordered,
        "max_confidence_adjustment": 0.10, "overlay_never_trades": True,
        "overlay_cannot_change_active_regime": True,
    }


def _rc_oos_buckets(model: RegimeConfidenceModel, rows: list[dict[str, str]]) -> dict[str, object]:
    """Validation rows split into low/mid/high by predicted ±0.10 nudge, each bucket's avg realised
    directional efficiency - a calibrated overlay puts higher realised efficiency in higher buckets.
    """
    scored: list[tuple[float, float]] = []
    for r in rows:
        realised = _to_float(r.get("directional_efficiency"))
        if realised is None:
            continue
        scored.append((model.predict_adjustment(r), realised))
    if len(scored) < 3:
        return {"low": None, "mid": None, "high": None, "n": len(scored)}
    scored.sort(key=lambda t: t[0])
    third = len(scored) // 3
    low, high = scored[:third], scored[-third:]
    mid = scored[third:-third] if len(scored) > 2 * third else []
    return {"low": _avg_r(low), "mid": _avg_r(mid), "high": _avg_r(high), "n": len(scored)}


def _ml_oos_buckets(model: SignalQualityModel, rows: list[dict[str, str]]) -> dict[str, object]:
    """Validation rows split into low/mid/high by predicted ml_score, with each bucket's avg R."""
    scored: list[tuple[float, float]] = []
    for r in rows:
        outcome = _to_float(r.get("outcome_R"))
        if outcome is None:
            continue
        s = float(ml_score(model.predict(r)))
        scored.append((s, outcome))
    if len(scored) < 3:
        return {"low": None, "mid": None, "high": None, "n": len(scored)}
    scored.sort(key=lambda t: t[0])
    third = len(scored) // 3
    low, high = scored[:third], scored[-third:]
    mid = scored[third:-third] if len(scored) > 2 * third else []
    return {
        "low": _avg_r(low), "mid": _avg_r(mid), "high": _avg_r(high), "n": len(scored),
    }


def _buckets_monotone(buckets: dict[str, object]) -> bool:
    """True only if all three OOS buckets are present and strictly ordered high > mid > low (§14).

    Strict ordering (not >=) means a flat, non-discriminating model - one where ML adds nothing -
    does not pass; the middle bucket must sit between the extremes, per the §14 monotonicity rule.
    """
    low, mid, high = buckets.get("low"), buckets.get("mid"), buckets.get("high")
    if not all(isinstance(b, int | float) for b in (low, mid, high)):
        return False
    return high > mid > low  # type: ignore[operator]


def _row_decision_time(row: dict[str, str]) -> datetime:
    """Parse a candidate row's decision timestamp (UTC). Unparseable -> epoch min (sorts first)."""
    raw = (row.get("timestamp") or "").strip()
    try:
        parsed = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _avg_r(pairs: list[tuple[float, float]]) -> float | None:
    return round(sum(p[1] for p in pairs) / len(pairs), 6) if pairs else None


def _to_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def step_backtest_gate(run: WorkflowRun, ctx: StepContext, prog: Progress) -> StepResult:
    """Gate A - backtest->paper promotion (CLAUDE.md §14). Consumes the R9 promotion evidence.

    A strategy may be promoted to paper only when the dataset is substantial/clean (the dataset
    readiness ``gate_a_passed``) AND its scoring/router selection demonstrably adds value after
    costs (the §14 performance + value-added criteria computed into the candidate report: profit
    factor, avg R, drawdown, score-bucket monotonicity, single-symbol concentration, and the ranked
    selector beating the first-valid + random-valid baselines with positive router value).

    Unlike the dataset gate, THIS step is a real pass/fail: it fails when the strategy has not shown
    edge, which is the point of a promotion gate. It places no orders and unlocks only the (still
    locked) paper-promotion step - it does not start a paper session.
    """
    prog(40, "reading candidate dataset report")
    report = _read_report(ctx, run)
    raw_evidence = report.get("performance_evidence")
    evidence = raw_evidence if isinstance(raw_evidence, dict) else {}
    dataset_ready = bool(run.gate_results.get("gate_a_passed", False))
    performance_passed = bool(evidence.get("gate_a_performance_passed", False))
    passed = dataset_ready and performance_passed
    blockers: list[str] = []
    if not dataset_ready:
        blockers.append("dataset_readiness_gate_a_not_passed")
    if not performance_passed:
        blockers.append("performance_or_value_added_not_passed")

    prog(80, "writing backtest_gate_report")
    gate_report = {
        "backtest_gate_passed": passed,
        "backtest_gate_blockers": blockers,
        "dataset_readiness_passed": dataset_ready,
        "performance_passed": performance_passed,
        "performance_evidence": evidence,
        "created_at": datetime.now(UTC).isoformat(),
        "source_artifacts": [_REPORT_FILE, "gate_a_report.json"],
        "note": (
            "Gate A backtest->paper promotion (§14). Fails until the strategy shows edge after "
            "costs AND the ranked selector beats the first-valid/random-valid baselines. Promotion "
            "to a paper session still requires a human decision; this gate never places orders."
        ),
    }
    name = _write_json(ctx, run, "backtest_gate_report.json", gate_report)
    prog(100, "done")
    return StepResult(
        passed=passed,
        summary={
            "backtest_gate_passed": passed, "backtest_gate_blockers": blockers,
            "dataset_readiness_passed": dataset_ready, "performance_passed": performance_passed,
        },
        artifacts={"backtest_gate_report": name},
        gate_results={"backtest_gate_passed": passed},
        error=None if passed else "backtest_gate_not_passed",
    )


EXECUTORS = {
    WorkflowStep.symbol_discovery: step_symbol_discovery,
    WorkflowStep.symbol_selection: step_symbol_selection,
    WorkflowStep.historical_download: step_historical_download,
    WorkflowStep.download_validation: step_download_validation,
    WorkflowStep.data_validation: step_data_validation,
    WorkflowStep.universe_selection: step_universe_selection,
    WorkflowStep.multi_timeframe_build: step_multi_timeframe_build,
    WorkflowStep.candidate_generation: step_candidate_generation,
    WorkflowStep.dataset_evidence_gate: step_dataset_evidence_gate,
    WorkflowStep.threshold_diagnostics: step_threshold_diagnostics,
    WorkflowStep.ml_readiness_gate: step_ml_readiness_gate,
    WorkflowStep.ml_training: step_ml_training,
    WorkflowStep.backtest_gate: step_backtest_gate,
}


def execute(
    step: WorkflowStep, run: WorkflowRun, ctx: StepContext, prog: Progress | None = None
) -> StepResult:
    """Execute an implemented step; never called for the future disabled (ML/trading) steps."""
    executor = EXECUTORS.get(step)
    if executor is None:
        return StepResult(passed=False, error=f"step_not_implemented: {step.value}")
    progress = prog or Progress()
    try:
        return executor(run, ctx, progress)
    except StepCancelledError:
        raise  # cancellation is not a failure - the executor marks the job/step CANCELLED
    except Exception as exc:
        return StepResult(passed=False, error=f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------- helpers
def build_research_manager(
    symbols: list[str], mode: TradingMode = TradingMode.backtest
) -> PortfolioRiskManager:
    """The single permissive research portfolio-risk manager builder (backtest/paper/demo).

    Its registry allows exactly ``mode`` for each symbol, so the manager's mode check lines up with
    whichever runner mode the caller uses (candidate-gen/backtest, paper, shadow, or bybit_demo).
    """
    from dataclasses import replace

    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({mode})
    for s in symbols:
        cfg = reg.get(s)
        if cfg is not None:
            reg.upsert(replace(cfg, enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=D("9"), max_correlated_risk_pct=D("9"),
        ),
    )


# §14 backtest->paper performance thresholds (CLAUDE.md §14). Reported, not enforced (report-only):
# gate_a_passed stays dataset-readiness; these inform the human backtest->paper promotion review.
GATE_A_PERF_MIN_PROFIT_FACTOR = 1.15
GATE_A_PERF_MIN_AVG_R = 0.05
GATE_A_PERF_MAX_DRAWDOWN_PCT = 12.0
GATE_A_PERF_MAX_SINGLE_SYMBOL_SHARE_PCT = 35.0


def _score_bucket_monotone(bucket_metrics: Mapping[str, object]) -> bool | None:
    """True if the top score bucket's avg R >= the bottom's (§14); None if too few buckets."""
    points: list[tuple[float, float]] = []
    for label, stats in bucket_metrics.items():
        avg = stats.get("avg_outcome_R") if isinstance(stats, dict) else None
        if isinstance(avg, int | float):
            try:
                lo = float(str(label).split("-", 1)[0])
            except (ValueError, IndexError):
                lo = 0.0
            points.append((lo, float(avg)))
    if len(points) < 2:
        return None
    points.sort()
    return points[-1][1] >= points[0][1]


def _max_single_symbol_profit_share(trades: Sequence[object]) -> float | None:
    """Max single symbol's share (%) of net profit. None when there's no net profit (undefined)."""
    if not trades:
        return None
    by_symbol: dict[str, float] = {}
    for t in trades:
        sym, pnl = getattr(t, "symbol", ""), float(getattr(t, "net_pnl", 0.0))
        by_symbol[sym] = by_symbol.get(sym, 0.0) + pnl
    total = sum(by_symbol.values())
    if total <= 0:
        return None
    return round(100.0 * max(by_symbol.values()) / total, 2)


def _baseline_rows(
    recorded: Sequence[object], outcomes: Mapping[str, object]
) -> list[CandidateLabelRow]:
    """Build the §14 baseline-comparison rows from labelled candidates (R9).

    One row per candidate that cleared the hard gates AND carries an independent forward label; the
    decision cycle is the candidate's decision timestamp (candidates sharing a timestamp compete in
    one cycle). Hard-gate-rejected or unlabelled candidates are excluded - never tradeable.
    """
    rows: list[CandidateLabelRow] = []
    for c in recorded:
        cid = str(getattr(c, "candidate_id", ""))
        outcome = outcomes.get(cid)
        if outcome is None:
            continue
        if getattr(c, "hard_rejection_reason", None) is not None:
            continue
        if getattr(c, "selection_status", "") == SelectionStatus.rejected_hard_gate.value:
            continue
        final_score = getattr(c, "final_score", None)
        timestamp = getattr(c, "timestamp", None)
        rows.append(
            CandidateLabelRow(
                cycle=timestamp.isoformat() if timestamp is not None else "",
                candidate_id=cid,
                score=float(final_score) if final_score is not None else 0.0,
                outcome_R=float(getattr(outcome, "realized_R", 0.0)),
                valid=True,
            )
        )
    return rows


def _entry_quality_records(
    sink: ListCandidateSink, candles_by_symbol: dict[str, list[Kline]]
) -> list[CandidateRecord]:
    """Build entry-quality records: each labelled candidate's capped outcome + a no-target re-sim.

    The capped outcome (fixed stop + take-profit) is the recorded label; the no-target re-sim (stop
    + time-exit only, take_profit removed) shows the entry's edge apart from the cap. Forward
    candles are sliced strictly after the decision bar, like the labeller.
    """
    open_times = {s: [k.open_time for k in c] for s, c in candles_by_symbol.items()}
    records: list[CandidateRecord] = []
    for c in sink.recorded:
        outcome = sink.outcomes.get(c.candidate_id)
        opens = open_times.get(c.symbol)
        if outcome is None or opens is None:
            continue
        start = bisect.bisect_right(opens, c.timestamp)
        forward = candles_by_symbol[c.symbol][start : start + LABEL_MAX_HOLDING_BARS]
        no_target = simulate_candidate_outcome(
            replace(c, take_profit=None), forward, max_holding_bars=LABEL_MAX_HOLDING_BARS
        )
        records.append(
            CandidateRecord(
                module=c.strategy_module,
                regime=c.active_regime or "unknown",
                capped_r=float(outcome.realized_R),
                mfe_r=float(outcome.MFE_R),
                mae_r=float(outcome.MAE_R),
                no_target_r=float(no_target.realized_R) if no_target else float(outcome.realized_R),
                no_target_mfe_r=float(no_target.MFE_R) if no_target else float(outcome.MFE_R),
                passed=c.hard_rejection_reason is None,
            )
        )
    return records


def _trade_metrics_report(
    sink: ListCandidateSink, executed_ids: set[str]
) -> dict[str, object]:
    """Full R-multiple metrics (win rate / avg win R / avg loss R / expectancy / PF / MFE / MAE),
    grouped by symbol / strategy / side / time (day, week, month), for two populations:

    * ``executed`` - the candidates the runner actually opened (the real trade book, with the
      runner's realised outcomes); the canonical population for win rate / PF / expectancy.
    * ``passing`` - every hard-gate-cleared (tradeable) candidate with a label (independent re-sim),
      the broader entry-edge view before portfolio risk selection narrows it to the book.
    """
    executed = _r_metric_records(sink, lambda c: c.candidate_id in executed_ids)
    passing = _r_metric_records(sink, lambda c: c.hard_rejection_reason is None)
    return {
        "executed": r_metrics.metrics_report(executed),
        "passing": r_metrics.metrics_report(passing),
        "legend": {
            "population_executed": "candidates the runner actually opened - the real trade book",
            "population_passing": "hard-gate-cleared candidates (independent re-sim) - entry edge",
            "expectancy_r": "mean realised R per trade",
            "profit_factor": "gross win R / |gross loss R| (in R)",
            "winner_mae_r": "avg adverse R taken by winners",
            "loser_mfe_r": "avg favourable R reached then lost by losers",
        },
    }


def _r_metric_records(
    sink: ListCandidateSink, include: Callable[[CandidateSignal], bool]
) -> list[r_metrics.TradeRecord]:
    """TradeRecords for candidates that satisfy ``include`` AND carry an outcome label."""
    records: list[r_metrics.TradeRecord] = []
    for c in sink.recorded:
        outcome = sink.outcomes.get(c.candidate_id)
        if outcome is None or not include(c):
            continue
        records.append(
            r_metrics.TradeRecord(
                symbol=c.symbol,
                strategy=c.strategy_module,
                side=c.direction.value,
                timestamp=c.timestamp,
                realized_r=float(outcome.realized_R),
                mfe_r=float(outcome.MFE_R),
                mae_r=float(outcome.MAE_R),
            )
        )
    return records


def _performance_evidence(
    run_result: PortfolioRunResult | None,
    outcomes: Mapping[str, object],
    bucket_metrics: Mapping[str, object],
    *,
    recorded: Sequence[object] = (),
) -> dict[str, object]:
    """§14 backtest->paper promotion evidence (CLAUDE.md §14/§15) - REPORT-ONLY, never a blocker.

    Surfaces the full edge-AND-value evidence for the human promotion review: profit factor /
    drawdown / single-symbol concentration from the executed trades, average R across the labelled
    dataset, score-bucket monotonicity, and - the R9 addition - whether the ranked selector beats
    the first-valid and random-valid baselines and adds positive scoring/router value over taking
    any valid candidate. ``gate_a_performance_passed`` requires ALL of these; it is informational
    only - ``gate_a_passed`` stays dataset-readiness so the ML workflow is never blocked by it.
    """
    trades = list(run_result.trades) if run_result is not None else []
    equity = run_result.starting_equity if run_result is not None else D("100")
    metrics = compute_metrics(trades, starting_equity=equity)
    pf = float(metrics.profit_factor) if metrics.profit_factor is not None else None
    # metrics.max_drawdown_pct is a FRACTION (drawdown/peak, 0-1); the §14 threshold is a PERCENT
    # (12.0 == 12%). Convert to percent so the check + report use the same unit (a 100% blow-up must
    # read as 100.0, not 1.0, and must fail the <= 12% gate).
    dd_pct = float(metrics.max_drawdown_pct) * 100.0
    labeled_rs = [float(getattr(o, "realized_R", 0.0)) for o in outcomes.values()]
    avg_r = round(sum(labeled_rs) / len(labeled_rs), 4) if labeled_rs else None
    monotone = _score_bucket_monotone(bucket_metrics)
    share = _max_single_symbol_profit_share(trades)
    baselines = baseline_comparison(_baseline_rows(recorded, outcomes))
    passed = (
        pf is not None and pf >= GATE_A_PERF_MIN_PROFIT_FACTOR
        and avg_r is not None and avg_r >= GATE_A_PERF_MIN_AVG_R
        and monotone is True
        and dd_pct <= GATE_A_PERF_MAX_DRAWDOWN_PCT
        and (share is None or share <= GATE_A_PERF_MAX_SINGLE_SYMBOL_SHARE_PCT)
        and baselines.ranked_beats_first_valid
        and baselines.ranked_beats_random_valid
        and baselines.router_value_added_positive
    )
    return {
        "executed_trade_count": len(trades),
        "executed_profit_factor": pf,
        "executed_net_profit": str(metrics.net_profit),
        "executed_max_drawdown_pct": round(dd_pct, 4),
        "avg_R_labeled_dataset": avg_r,
        "score_bucket_monotone": monotone,
        "max_single_symbol_profit_share_pct": share,
        "baseline_comparison": baselines.to_dict(),
        "gate_a_performance_passed": passed,
        "thresholds": {
            "min_profit_factor": GATE_A_PERF_MIN_PROFIT_FACTOR,
            "min_avg_R": GATE_A_PERF_MIN_AVG_R,
            "max_drawdown_pct": GATE_A_PERF_MAX_DRAWDOWN_PCT,
            "max_single_symbol_share_pct": GATE_A_PERF_MAX_SINGLE_SYMBOL_SHARE_PCT,
        },
        "note": (
            "report-only: NOT a blocker. gate_a_passed remains dataset-readiness; these §14 "
            "performance + value-added criteria are for the manual backtest->paper promotion."
        ),
    }


def _build_report(
    run: WorkflowRun,
    sink: ListCandidateSink,
    *,
    n_symbols: int,
    date_range_days: float,
    tf_quality: dict[str, object],
    run_result: PortfolioRunResult | None = None,
    executed_ids: set[str] | None = None,
) -> dict[str, object]:
    recorded = sink.recorded
    outcomes = sink.outcomes
    selected = [c for c in recorded if c.selection_status == SelectionStatus.selected.value]
    # "Executed" = candidates the runner actually opened (Gate-A evidence). After independent
    # labelling every candidate has an outcome, so this must use the captured executed set, not
    # mere presence of a label. Falls back to label-presence when not provided (older callers).
    if executed_ids is not None:
        executed = [c for c in selected if c.candidate_id in executed_ids]
    else:
        executed = [c for c in selected if c.candidate_id in outcomes]
    score_report = score_bucket_report(recorded)
    labels = validate_outcome_labels(recorded, outcomes)
    eligible_symbols = run.universe_size if run.input_data_path else n_symbols
    readiness = ml_readiness(
        total_candidates=len(recorded),
        executed_selected_candidates=len(executed),
        candidates_with_outcome_labels=len(outcomes),
        eligible_symbols=eligible_symbols,
        date_range_days=date_range_days,
        label_leakage_check_passed=bool(labels["label_leakage_check_passed"]),
        historical_data_quality_passed=True,
    )
    bucket_metrics = outcome_bucket_report(recorded, outcomes)
    selected_universe = len(run.selected_symbols) if run.selected_symbols else eligible_symbols
    gate_a = evaluate_gate_a(
        {
            "historical_data_quality_passed": True,
            "eligible_symbols": eligible_symbols,
            "selected_universe_size": selected_universe,
            "date_range_days": date_range_days,
            "total_candidates": len(recorded),
            "executed_selected_candidates": len(executed),
            "candidates_with_outcome_labels": len(outcomes),
            "label_leakage_check_passed": bool(labels["label_leakage_check_passed"]),
            "timeframe_data_quality_passed": bool(tf_quality["symbols_with_sufficient_warmup"])
            and not tf_quality["symbols_blocked_by_insufficient_history"],
        }
    ).to_dict()
    # Explicit decision-pipeline stages (P2J): raw -> hard-gate-passed -> rules-passed ->
    # final-passed -> selected -> executed, so the evidence distinguishes raw candidates from
    # those that would clear the rules/final thresholds.
    hard_passed = [
        c for c in recorded
        if c.selection_status != SelectionStatus.rejected_hard_gate.value
        and c.hard_rejection_reason is None
    ]
    rules_passed = [
        c for c in hard_passed if c.rules_score is not None and c.rules_score >= D("0.62")
    ]
    final_passed = [
        c for c in hard_passed if c.final_score is not None and c.final_score >= D("0.66")
    ]
    gating_stages = {
        "raw_candidates": len(recorded),
        "hard_gate_passed": len(hard_passed),
        "rules_score_passed": len(rules_passed),
        "final_score_passed": len(final_passed),
        "selected": len(selected),
        "executed": len(executed),
        "long_candidates": sum(1 for c in recorded if c.direction.value == "long"),
        "short_candidates": sum(1 for c in recorded if c.direction.value == "short"),
    }
    return {
        "total_candidates": len(recorded),
        "selected_candidates": len(selected),
        "rejected_candidates": sum(
            1 for c in recorded if c.selection_status.startswith("rejected")
        ),
        "executed_selected_candidates": len(executed),
        "candidates_with_outcome_labels": len(outcomes),
        "gating_stages": gating_stages,
        "candidate_count_by_symbol": dict(Counter(c.symbol for c in recorded)),
        "candidate_count_by_strategy_module": dict(Counter(c.strategy_module for c in recorded)),
        "candidate_count_by_active_regime": dict(score_report.by_regime),
        "selected_count_by_active_regime": dict(score_report.selected_by_regime),
        "rejection_reason_counts": dict(score_report.rejections_by_reason),
        "score_distribution": dict(score_report.by_bucket),
        "setup_quality_distribution": dict(score_report.setup_quality_buckets),
        "regime_confidence_distribution": dict(score_report.regime_confidence_buckets),
        "score_bucket_outcome_metrics": bucket_metrics,
        "performance_evidence": _performance_evidence(
            run_result, outcomes, bucket_metrics, recorded=recorded
        ),
        "outcome_label_validation": labels,
        "date_range_days": round(date_range_days, 2),
        "ml_readiness": readiness,
        "timeframe_data_quality": tf_quality,
        "gate_a": gate_a,
    }


def _date_range_days(run: WorkflowRun, candles_1m: dict[str, list[Kline]]) -> float:
    times = [c.open_time for candles in candles_1m.values() for c in candles[:1] + candles[-1:]]
    if not times:
        return 0.0
    return (max(times) - min(times)).total_seconds() / 86400.0


_CSV_COLUMNS = [
    "candidate_id", "timestamp", "symbol", "strategy_module", "direction", "active_regime",
    "regime_confidence", "rules_score", "hybrid_score", "setup_quality",
    # ML signal-quality numeric features (CLAUDE.md §12) so ML_TRAINING has the full snapshot.
    "risk_R", "rr_planned", "trend_score", "range_score", "breakout_score", "chop_score",
    # Regime-confidence overlay features (R7): the deterministic router scores at decision time, in
    # the exact key names the live router feeds the overlay (regime_confidence_features).
    "trend_up_score", "trend_down_score",
    "relative_strength_rank_1h", "relative_strength_rank_4h", "volume_rank", "liquidity_rank",
    "volatility_percentile",
    "selection_status",
    "selected_for_execution", "hard_rejection_reason", "outcome_R", "positive_R", "hit_stop_first",
    "time_to_exit",
    # Forward directional-efficiency label over the next 12 closed 5m bars (R7 / CLAUDE.md §10), the
    # offline regression target for the regime-confidence overlay. Blank when too few forward bars.
    "directional_efficiency",
]


def _label_all_candidates(
    sink: ListCandidateSink, candles_by_symbol: dict[str, list[Kline]]
) -> None:
    """Independently label EVERY recorded candidate that still lacks an outcome (CLAUDE.md §11-§12).

    Each candidate is simulated on its own symbol's candles strictly after its decision bar
    (next-bar fill, conservative broker), so non-executed candidates are labelled too - removing the
    executed-only selection bias and giving ML training the full unbiased dataset. The runner's real
    executed outcomes are kept as-is.

    EVERY recorded candidate is labelled, not just the executed or the selected ones (CLAUDE.md §11:
    "selected and non-selected candidates available for ML/scoring analysis"). A candidate that was
    context-rejected by a hard gate (e.g. weak relative strength, pullback out of band) still has
    valid trade geometry and is a real counterfactual the model should learn from; only candidates
    that genuinely cannot be a trade (no stop / invalid RR) are unlabellable, and
    :func:`simulate_candidate_outcome` already returns ``None`` for those.

    The forward window is bounded to a FIXED horizon (``LABEL_MAX_HOLDING_BARS``) so every candidate
    is labelled over the same span - an unbounded window would make an early candidate's outcome
    depend on calendar position (it could hold to end-of-data) rather than on setup quality. Forward
    candles are sliced by binary search on the per-symbol ``open_time`` (the loader guarantees
    ascending order), so labelling is O(candidates x log candles), not a full rescan per candidate.
    """
    open_times_by_symbol = {
        symbol: [k.open_time for k in candles] for symbol, candles in candles_by_symbol.items()
    }
    for candidate in sink.recorded:
        if candidate.candidate_id in sink.outcomes:
            continue  # keep the runner's realised outcome for an actually-executed candidate
        candles = candles_by_symbol.get(candidate.symbol, ())
        open_times = open_times_by_symbol.get(candidate.symbol)
        if open_times is None:
            continue
        start = bisect.bisect_right(open_times, candidate.timestamp)  # first bar after decision
        forward = candles[start : start + LABEL_MAX_HOLDING_BARS]
        outcome = simulate_candidate_outcome(
            candidate, forward, max_holding_bars=LABEL_MAX_HOLDING_BARS,
            exit_policy=candidate.exit_policy,  # each strategy's own trade management
        )
        if outcome is not None:
            sink.update_outcome(candidate.candidate_id, outcome)


def _directional_efficiency_by_candidate(
    sink: ListCandidateSink, candles_by_symbol: dict[str, list[Kline]]
) -> dict[str, float]:
    """Forward directional-efficiency label per candidate over the next 12 closed 5m bars (R7).

    The label is the deterministic forward efficiency of the *5m decision stream* after each
    candidate's decision bar - a regime-level forward outcome (CLAUDE.md §10
    ``label_directional_efficiency_next_12_5m_bars``), used only to train the offline
    regime-confidence overlay, never at inference. Candidates sharing a (symbol, decision-time) bar
    share the label, as they share the regime snapshot. Forward 5m bars are sliced strictly after
    the decision timestamp (``bisect_right``) so the label can never see the decision bar itself.
    Returns only candidates with enough forward bars to measure (>= 3); the rest stay unlabelled.
    """
    frames = build_timeframes(candles_by_symbol)
    open_times_5m = {sym: [k.open_time for k in f.decision_5m] for sym, f in frames.items()}
    labels: dict[str, float] = {}
    for candidate in sink.recorded:
        frame = frames.get(candidate.symbol)
        opens = open_times_5m.get(candidate.symbol)
        if frame is None or opens is None:
            continue
        start = bisect.bisect_right(opens, candidate.timestamp)  # first 5m bar after the decision
        forward = frame.decision_5m[start : start + DIRECTIONAL_EFFICIENCY_HORIZON_5M]
        label = directional_efficiency_label(forward)
        if label is not None:
            labels[candidate.candidate_id] = label
    return labels


def _export_csv(
    sink: ListCandidateSink,
    path: Path,
    *,
    directional_efficiency: Mapping[str, float] | None = None,
) -> None:
    efficiency = directional_efficiency or {}
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_COLUMNS)
        writer.writeheader()
        for c in sink.recorded:
            event = candidate_to_event(c, bot_instance_id="opus", trading_mode="backtest")
            outcome = sink.outcomes.get(c.candidate_id)
            if outcome is not None:
                event.outcome_R = outcome.realized_R
                event.positive_R = outcome.positive_R
                event.hit_stop_first = outcome.hit_stop_first
                event.time_to_exit = outcome.time_to_exit_bars
            row = {
                col: ("" if getattr(event, col, None) is None else getattr(event, col))
                for col in _CSV_COLUMNS
            }
            # Regime-confidence overlay columns the event object does not carry (sourced directly
            # from the candidate's decision-time regime scores + the forward efficiency label).
            row["trend_up_score"] = _regime_score_str(c.regime_scores, "trend_up", "trend")
            row["trend_down_score"] = _regime_score_str(c.regime_scores, "trend_down")
            eff = efficiency.get(c.candidate_id)
            row["directional_efficiency"] = "" if eff is None else eff
            writer.writerow(row)


def _regime_score_str(scores: Mapping[str, str], *keys: str) -> str:
    """First present regime score (by key preference) as a string, or "" if none present."""
    for key in keys:
        if key in scores:
            return scores[key]
    return ""
