"""Paper trading session over a frozen universe (P2M).

Runs the **canonical** decision path - regime router -> alpha modules generate candidates ->
deterministic rules/ML scoring -> ranked selection -> PortfolioRiskManager approval -> paper
execution - over a frozen universe's downloaded 1m candles, in ``TradingMode.paper``. It is the
paper analogue of the research backtest: same engine, but paper mode and **daily-health-gated** so a
symbol marked disabled-for-new-entries is not traded (its existing position, if any, is never
force-closed - that is the deterministic risk/emergency layer's job, not this one).

Paper only. It never places real/demo/mainnet orders and never enables demo. The runner is the
existing :class:`PortfolioPaperRunner`; this module only selects the tradeable symbols, runs it, and
summarises the result + emits ``paper.runner.*`` events.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.analytics.metrics import compute_metrics
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import PortfolioPaperRunner
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.research.steps import _WarmupOnly
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus

_D = Decimal
_DEFAULT_EQUITY = Decimal("100")  # CLAUDE.md: ~$100 demo/live risk assumption


@dataclass
class PaperSessionResult:
    """Summary of one paper session. ``demo_enabled`` is always False - paper only (P2M)."""

    session_id: str
    created_at: str
    universe_id: str | None
    trading_mode: str
    symbols_total: int
    symbols_traded: int
    health_excluded_symbols: list[str]
    opened: int
    closed: int
    trade_count: int
    metrics: dict[str, object]
    run: dict[str, object]
    # Gate B (paper->shadow) signals captured from this session (P2N).
    candidates_recorded: int = 0
    duplicate_decisions: int = 0
    no_trade_decisions: int = 0
    demo_enabled: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "created_at": self.created_at,
            "universe_id": self.universe_id,
            "trading_mode": self.trading_mode,
            "symbols_total": self.symbols_total,
            "symbols_traded": self.symbols_traded,
            "health_excluded_symbols": self.health_excluded_symbols,
            "opened": self.opened,
            "closed": self.closed,
            "trade_count": self.trade_count,
            "candidates_recorded": self.candidates_recorded,
            "duplicate_decisions": self.duplicate_decisions,
            "no_trade_decisions": self.no_trade_decisions,
            "metrics": self.metrics,
            "run": self.run,
            "demo_enabled": self.demo_enabled,
            "warnings": self.warnings,
        }


def run_paper_session(
    candles_by_symbol: dict[str, list[Kline]],
    *,
    session_id: str,
    universe_id: str | None = None,
    disabled_symbols: Sequence[str] = (),
    starting_equity: Decimal = _DEFAULT_EQUITY,
    progress_cb: Callable[[float], None] | None = None,
    event_sink: EventSink | None = None,
) -> PaperSessionResult:
    """Run a health-gated paper session over the frozen universe's candles (canonical path)."""
    created = datetime.now(UTC).isoformat()
    disabled = set(disabled_symbols)
    excluded = sorted(s for s in candles_by_symbol if s in disabled)
    enabled = {s: c for s, c in candles_by_symbol.items() if s not in disabled and c}
    _emit(event_sink, "started", session_id,
          message=f"paper session · {len(enabled)} tradeable symbols")

    warnings: list[str] = []
    if not enabled:
        warnings.append("no_tradeable_symbols_after_health_gating")
        result = _empty_result(session_id, created, universe_id, len(candles_by_symbol), excluded,
                               starting_equity, warnings)
        _emit(event_sink, "completed", session_id, progress_percent=100,
              summary={"trade_count": 0, "symbols_traded": 0})
        return result

    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=_paper_manager(list(enabled)),
        strategies={s: _WarmupOnly() for s in enabled},
        trading_mode=TradingMode.paper,
        starting_equity=starting_equity,
        market_context_symbols=(),
        regime_router=RegimeRouterV2(),
        alpha_modules=PRODUCTION_MODULES,
        candidate_sink=sink,
    )

    last_pct = [-1]

    def _progress(frac: float) -> None:
        if progress_cb is not None:
            progress_cb(frac)
        pct = int(frac * 100)
        if pct != last_pct[0]:  # throttle: one event per integer percent, not per bar
            last_pct[0] = pct
            _emit(event_sink, "progress", session_id, progress_percent=pct,
                  message="paper decision loop")

    run_result = runner.run_multi_timeframe(enabled, progress_cb=_progress)
    metrics = compute_metrics(run_result.trades, starting_equity=starting_equity)
    result = PaperSessionResult(
        session_id=session_id, created_at=created, universe_id=universe_id,
        trading_mode=TradingMode.paper.value, symbols_total=len(candles_by_symbol),
        symbols_traded=len(enabled), health_excluded_symbols=excluded,
        opened=run_result.opened, closed=run_result.closed,
        trade_count=len(run_result.trades), metrics=metrics.to_dict(),
        candidates_recorded=len(sink.recorded),
        duplicate_decisions=_duplicate_decisions(sink.recorded),
        no_trade_decisions=_no_trade_decisions(sink.recorded),
        run=run_result.to_dict(), warnings=warnings,
    )
    _emit(event_sink, "completed", session_id, progress_percent=100,
          summary={"trade_count": result.trade_count, "symbols_traded": result.symbols_traded})
    return result


def _empty_result(
    session_id: str, created: str, universe_id: str | None, total: int,
    excluded: list[str], starting_equity: Decimal, warnings: list[str],
) -> PaperSessionResult:
    metrics = compute_metrics([], starting_equity=starting_equity)
    return PaperSessionResult(
        session_id=session_id, created_at=created, universe_id=universe_id,
        trading_mode=TradingMode.paper.value, symbols_total=total, symbols_traded=0,
        health_excluded_symbols=excluded, opened=0, closed=0, trade_count=0,
        metrics=metrics.to_dict(), run={}, warnings=warnings,
    )


def _paper_manager(symbols: list[str]) -> PortfolioRiskManager:
    """Risk manager whose registry allows TradingMode.paper (mirrors the research backtest one)."""
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.paper})
    for s in symbols:
        cfg = reg.get(s)
        if cfg is not None:
            reg.upsert(replace(cfg, enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=_D("9"), max_correlated_risk_pct=_D("9"),
        ),
    )


def _duplicate_decisions(candidates: Sequence[CandidateSignal]) -> int:
    """Count duplicate decisions: the same (symbol, decision timestamp, direction) emitted twice.

    A correct decision loop proposes a symbol/direction at most once per decision bar (Gate B).
    """
    seen: set[tuple[str, str, str]] = set()
    dups = 0
    for c in candidates:
        key = (c.symbol, c.timestamp.isoformat(), str(c.direction))
        if key in seen:
            dups += 1
        else:
            seen.add(key)
    return dups


def _no_trade_decisions(candidates: Sequence[CandidateSignal]) -> int:
    """Count recorded candidates NOT selected for execution (so no-trade decisions are logged)."""
    return sum(1 for c in candidates if c.selection_status != SelectionStatus.selected.value)


def _emit(sink: EventSink | None, action: str, session_id: str, **extra: object) -> None:
    """Publish a paper.runner.* event (no-op without a sink; never raises to the caller)."""
    if sink is not None:
        sink.emit(f"paper.runner.{action}", runner_id=session_id, status=action, **extra)
