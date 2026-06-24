"""Shared canonical candidate generation (P2P-wire).

The single place that runs the canonical decision pipeline - regime router -> alpha modules generate
candidates -> deterministic rules/ML scoring -> ranked selection -> portfolio-risk approval - over a
frozen universe's 1m candles and returns the SELECTED candidates. Health-gated (a disabled symbol is
excluded from new entries). The shadow session reports these as order intents; the demo session
routes them to the demo execution adapter. Generation is mode-agnostic (runs the pipeline in
backtest mode to drive selection); each caller applies its own execution semantics.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.execution.portfolio_runner import MLScorer, PortfolioPaperRunner
from crypto_trading_bot.ml.signal_quality import SignalQualityModel, SignalQualityScorer
from crypto_trading_bot.regime.ml_confidence import RegimeConfidenceModel, RegimeConfidenceScorer
from crypto_trading_bot.regime.router_v2 import RegimeRouterV2
from crypto_trading_bot.research.steps import _WarmupOnly, build_research_manager
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus

SIGNAL_QUALITY_MODEL_FILE = "signal_quality_model.pkl"
REGIME_CONFIDENCE_MODEL_FILE = "regime_confidence_model.pkl"

__all__ = [
    "REGIME_CONFIDENCE_MODEL_FILE",
    "SIGNAL_QUALITY_MODEL_FILE",
    "build_research_manager",
    "load_regime_confidence_scorer",
    "load_signal_quality_scorer",
    "selected_candidates",
]


def load_signal_quality_scorer(run_dir: Path) -> SignalQualityScorer | None:
    """Load the trained signal-quality scorer from a run's artifact, or None if absent/unreadable.

    Absent model -> None -> the pipeline ranks rules-only (the documented fallback). A trained model
    only ranks candidates; it can never lift one whose rules_score is below the gate (hybrid_score).
    """
    # The artifact name is a fixed single component (no separators), so it stays inside run_dir -
    # the same containment guarantee safe_artifact_path enforces for every other run artifact.
    assert Path(SIGNAL_QUALITY_MODEL_FILE).name == SIGNAL_QUALITY_MODEL_FILE
    path = run_dir / SIGNAL_QUALITY_MODEL_FILE
    if not path.is_file():
        return None
    try:
        return SignalQualityScorer(SignalQualityModel.load(path))
    except Exception:  # a corrupt/incompatible artifact must degrade to rules-only, never crash
        return None


def load_regime_confidence_scorer(run_dir: Path) -> RegimeConfidenceScorer | None:
    """Load the regime-confidence overlay from a run's artifact, or None if absent/unreadable (R7).

    The training step writes ``regime_confidence_model.pkl`` ONLY when the walk-forward calibration
    gate passes, so artifact-presence == the overlay is enabled (CLAUDE.md §10: disabled by default
    until walk-forward passes). Absent/unreadable -> None -> the router runs without the overlay
    (its deterministic confidence is used as-is). Even when present, the overlay can only nudge
    confidence by ±0.10; it never changes the active regime, converts no-trade to tradeable, or
    bypasses a gate.
    """
    assert Path(REGIME_CONFIDENCE_MODEL_FILE).name == REGIME_CONFIDENCE_MODEL_FILE
    path = run_dir / REGIME_CONFIDENCE_MODEL_FILE
    if not path.is_file():
        return None
    try:
        return RegimeConfidenceScorer(RegimeConfidenceModel.load(path))
    except Exception:  # a corrupt/incompatible artifact must degrade to no-overlay, never crash
        return None


def selected_candidates(
    candles_by_symbol: dict[str, list[Kline]],
    *,
    disabled_symbols: Sequence[str] = (),
    progress_cb: Callable[[float], None] | None = None,
    ml_scorer: MLScorer | None = None,
    regime_confidence_scorer: RegimeConfidenceScorer | None = None,
) -> tuple[list[CandidateSignal], list[str]]:
    """Run the canonical pipeline over the in-scope universe; return (selected, excluded_symbols).

    ``excluded_symbols`` are the health-disabled symbols dropped from new entries (never traded).
    ``ml_scorer`` (the trained signal-quality model) advises ranking only; with ``None`` ranking is
    rules-only. ``regime_confidence_scorer`` (the trained R7 overlay) nudges the router's confidence
    by at most ±0.10; with ``None`` the router runs without it. Returns an empty selection when
    nothing is in scope.
    """
    disabled = set(disabled_symbols)
    excluded = sorted(s for s in candles_by_symbol if s in disabled)
    in_scope = {s: c for s, c in candles_by_symbol.items() if s not in disabled and c}
    if not in_scope:
        return [], excluded

    sink = ListCandidateSink()
    runner = PortfolioPaperRunner(
        manager=build_research_manager(list(in_scope)),
        strategies={s: _WarmupOnly() for s in in_scope},
        trading_mode=TradingMode.backtest,
        market_context_symbols=(),
        regime_router=RegimeRouterV2(ml_confidence=regime_confidence_scorer),
        alpha_modules=PRODUCTION_MODULES,
        candidate_sink=sink,
        ml_scorer=ml_scorer,
    )
    runner.run_multi_timeframe(in_scope, progress_cb=progress_cb)
    return sink.by_status(SelectionStatus.selected.value), excluded
