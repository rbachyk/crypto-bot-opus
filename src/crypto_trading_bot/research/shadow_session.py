"""Shadow session over a frozen universe (P2O).

Shadow generates **theoretical order intents** - it never places orders and never simulates PnL.
It runs the same canonical decision path as the research backtest / paper session (regime -> alpha
candidates -> scoring -> ranked selection -> portfolio-risk approval), then reports the *selected*
candidates as order intents and validates each one. This is the evidence for Gate C (shadow ->
demo); demo/mainnet stay locked.

Health-gated like the paper session: a daily-health-disabled symbol is excluded from new intents.
Read-only; no orders, no demo, no private exchange access.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.portfolio_runner import MLScorer
from crypto_trading_bot.regime.ml_confidence import RegimeConfidenceScorer
from crypto_trading_bot.research.canonical_pipeline import selected_candidates
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.signals.candidates import CandidateSignal

_MAX_INTENTS_PERSISTED = 200  # sample kept in the report; the count is exact


@dataclass
class ShadowSessionResult:
    """Summary of one shadow session. No PnL - intents only. ``demo_enabled`` is always False."""

    session_id: str
    created_at: str
    universe_id: str | None
    trading_mode: str
    symbols_total: int
    symbols_in_scope: int
    health_excluded_symbols: list[str]
    shadow_signals: int
    valid_intents: int
    invalid_intents: int
    intents: list[dict[str, object]]
    ml_scored: bool = False  # whether a trained signal-quality model advised ranking (P2Q-wire)
    demo_enabled: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "created_at": self.created_at,
            "universe_id": self.universe_id,
            "trading_mode": self.trading_mode,
            "symbols_total": self.symbols_total,
            "symbols_in_scope": self.symbols_in_scope,
            "health_excluded_symbols": self.health_excluded_symbols,
            "shadow_signals": self.shadow_signals,
            "valid_intents": self.valid_intents,
            "invalid_intents": self.invalid_intents,
            "intents": self.intents,
            "ml_scored": self.ml_scored,
            "demo_enabled": self.demo_enabled,
            "warnings": self.warnings,
        }


def run_shadow_session(
    candles_by_symbol: dict[str, list[Kline]],
    *,
    session_id: str,
    universe_id: str | None = None,
    disabled_symbols: Sequence[str] = (),
    progress_cb: Callable[[float], None] | None = None,
    event_sink: EventSink | None = None,
    ml_scorer: MLScorer | None = None,
    regime_confidence_scorer: RegimeConfidenceScorer | None = None,
) -> ShadowSessionResult:
    """Generate validated theoretical order intents over the frozen universe (no fills, no PnL).

    ``ml_scorer`` (the trained signal-quality model, when available) advises ranking only.
    ``regime_confidence_scorer`` (the trained R7 overlay, when enabled) nudges router confidence by
    at most ±0.10; with ``None`` the router runs without it.
    """
    created = datetime.now(UTC).isoformat()
    in_scope_count = len(
        [s for s, c in candles_by_symbol.items() if s not in set(disabled_symbols) and c]
    )
    _emit(event_sink, "started", session_id,
          message=f"shadow session · {in_scope_count} symbols in scope")

    warnings: list[str] = []
    last_pct = [-1]

    def _progress(frac: float) -> None:
        if progress_cb is not None:
            progress_cb(frac)
        pct = int(frac * 100)
        if pct != last_pct[0]:
            last_pct[0] = pct
            _emit(event_sink, "progress", session_id, progress_percent=pct,
                  message="shadow decision loop")

    selected, excluded = selected_candidates(
        candles_by_symbol, disabled_symbols=disabled_symbols, progress_cb=_progress,
        ml_scorer=ml_scorer, regime_confidence_scorer=regime_confidence_scorer,
    )
    symbols_in_scope = len(candles_by_symbol) - len(excluded)
    if symbols_in_scope == 0:
        warnings.append("no_symbols_in_scope_after_health_gating")
        result = ShadowSessionResult(
            session_id=session_id, created_at=created, universe_id=universe_id,
            trading_mode=TradingMode.shadow.value, symbols_total=len(candles_by_symbol),
            symbols_in_scope=0, health_excluded_symbols=excluded, shadow_signals=0,
            valid_intents=0, invalid_intents=0, intents=[], ml_scored=ml_scorer is not None,
            warnings=warnings,
        )
        _emit(event_sink, "completed", session_id, progress_percent=100,
              summary={"shadow_signals": 0})
        return result

    intents = [_to_intent(c) for c in selected]
    valid = sum(1 for c in selected if _intent_valid(c))
    result = ShadowSessionResult(
        session_id=session_id, created_at=created, universe_id=universe_id,
        trading_mode=TradingMode.shadow.value, symbols_total=len(candles_by_symbol),
        symbols_in_scope=symbols_in_scope, health_excluded_symbols=excluded,
        shadow_signals=len(selected), valid_intents=valid,
        invalid_intents=len(selected) - valid, intents=intents[:_MAX_INTENTS_PERSISTED],
        ml_scored=ml_scorer is not None, warnings=warnings,
    )
    _emit(event_sink, "completed", session_id, progress_percent=100,
          summary={"shadow_signals": result.shadow_signals, "valid_intents": result.valid_intents})
    return result


def _intent_valid(c: CandidateSignal) -> bool:
    """A theoretical order intent is valid if it has the geometry to be placed (no fills here)."""
    return (
        bool(c.symbol)
        and c.entry_reference_price > 0
        and c.stop_loss is not None
        and c.stop_loss > 0
        and c.planned_rr is not None
        and c.planned_rr > 0
        and c.risk_distance_pct is not None
        and c.risk_distance_pct > 0
    )


def _to_intent(c: CandidateSignal) -> dict[str, object]:
    return {
        "candidate_id": c.candidate_id,
        "timestamp": c.timestamp.isoformat(),
        "symbol": c.symbol,
        "direction": str(c.direction),
        "entry_reference_price": str(c.entry_reference_price),
        "stop_loss": str(c.stop_loss) if c.stop_loss is not None else None,
        "take_profit": str(c.take_profit) if c.take_profit is not None else None,
        "planned_rr": str(c.planned_rr) if c.planned_rr is not None else None,
        "risk_distance_pct": str(c.risk_distance_pct) if c.risk_distance_pct is not None else None,
        "valid": _intent_valid(c),
    }


def _emit(sink: EventSink | None, action: str, session_id: str, **extra: object) -> None:
    """Publish a shadow.runner.* event (no-op without a sink; never raises to the caller)."""
    if sink is not None:
        sink.emit(f"shadow.runner.{action}", runner_id=session_id, status=action, **extra)
