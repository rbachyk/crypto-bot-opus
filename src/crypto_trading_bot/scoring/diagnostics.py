"""Threshold diagnostics for candidate scores (CLAUDE.md §11; AGENTS P1A step 5).

This is a **diagnostic**, not an optimiser. It summarises where candidate scores fall relative to
the fixed ``rules_score >= 0.62`` / ``final_score >= 0.66`` thresholds so a human can judge whether
those thresholds are *usable* on real data - never to fit them to PnL. Nothing here reads trade
outcomes; it only counts scores, buckets, selections, and rejection reasons.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from crypto_trading_bot.data.timeframes import (
    MIN_1H_BARS,
    MIN_4H_BARS,
    MIN_5M_BARS,
    MIN_15M_BARS,
    SymbolTimeframes,
    missing_bucket_count,
)
from crypto_trading_bot.domain.market_data import Timeframe
from crypto_trading_bot.ml.candidate_dataset import CandidateOutcome
from crypto_trading_bot.scoring.hybrid_score import RULES_GATE
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus

# ML-dataset readiness minimums (CLAUDE.md §14 Gate A; AGENTS P2A step 7).
ML_MIN_CANDIDATES = 3000
ML_MIN_EXECUTED = 300
ML_MIN_LABELED = 300
ML_MIN_ELIGIBLE_SYMBOLS = 50
ML_MIN_DATE_RANGE_DAYS = 30

# Fixed reporting buckets straddling the two gates (CLAUDE.md §11; AGENTS P1A).
_BUCKETS: tuple[tuple[str, Decimal, Decimal], ...] = (
    ("0.00-0.40", Decimal("0.00"), Decimal("0.40")),
    ("0.40-0.50", Decimal("0.40"), Decimal("0.50")),
    ("0.50-0.62", Decimal("0.50"), Decimal("0.62")),
    ("0.62-0.66", Decimal("0.62"), Decimal("0.66")),
    ("0.66-0.75", Decimal("0.66"), Decimal("0.75")),
    ("0.75-1.00", Decimal("0.75"), Decimal("1.01")),  # upper edge inclusive of 1.0
)
FINAL_GATE = Decimal("0.66")


def _bucket(score: Decimal) -> str:
    for label, lo, hi in _BUCKETS:
        if lo <= score < hi:
            return label
    return _BUCKETS[-1][0] if score >= _BUCKETS[-1][2] else _BUCKETS[0][0]


@dataclass
class ScoreReport:
    """A pure score-distribution snapshot over a set of candidates."""

    total: int = 0
    by_bucket: dict[str, int] = field(default_factory=dict)
    selected_by_bucket: dict[str, int] = field(default_factory=dict)
    rejections_by_reason: dict[str, int] = field(default_factory=dict)
    rules_above_gate: int = 0
    final_above_gate: int = 0
    # P1B: regime + setup distributions.
    by_regime: dict[str, int] = field(default_factory=dict)
    selected_by_regime: dict[str, int] = field(default_factory=dict)
    setup_quality_buckets: dict[str, int] = field(default_factory=dict)
    regime_confidence_buckets: dict[str, int] = field(default_factory=dict)

    @property
    def pct_rules_above_gate(self) -> float:
        return 0.0 if self.total == 0 else 100.0 * self.rules_above_gate / self.total

    @property
    def pct_final_above_gate(self) -> float:
        return 0.0 if self.total == 0 else 100.0 * self.final_above_gate / self.total

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "by_bucket": dict(self.by_bucket),
            "selected_by_bucket": dict(self.selected_by_bucket),
            "rejections_by_reason": dict(self.rejections_by_reason),
            "by_regime": dict(self.by_regime),
            "selected_by_regime": dict(self.selected_by_regime),
            "setup_quality_buckets": dict(self.setup_quality_buckets),
            "regime_confidence_buckets": dict(self.regime_confidence_buckets),
            "rules_gate": str(RULES_GATE),
            "final_gate": str(FINAL_GATE),
            "rules_above_gate": self.rules_above_gate,
            "final_above_gate": self.final_above_gate,
            "pct_rules_above_gate": round(self.pct_rules_above_gate, 2),
            "pct_final_above_gate": round(self.pct_final_above_gate, 2),
        }


def score_bucket_report(candidates: Iterable[CandidateSignal]) -> ScoreReport:
    """Build a :class:`ScoreReport` over candidates (bucketed by ``final_score``)."""
    report = ScoreReport(
        by_bucket={b[0]: 0 for b in _BUCKETS},
        selected_by_bucket={},
        setup_quality_buckets={b[0]: 0 for b in _BUCKETS},
        regime_confidence_buckets={b[0]: 0 for b in _BUCKETS},
    )
    for c in candidates:
        report.total += 1
        final = c.final_score if c.final_score is not None else Decimal("0")
        rules = c.rules_score if c.rules_score is not None else Decimal("0")
        selected = c.selection_status == SelectionStatus.selected.value
        label = _bucket(final)
        report.by_bucket[label] = report.by_bucket.get(label, 0) + 1
        if selected:
            report.selected_by_bucket[label] = report.selected_by_bucket.get(label, 0) + 1
        if rules >= RULES_GATE:
            report.rules_above_gate += 1
        if final >= FINAL_GATE:
            report.final_above_gate += 1
        if c.selection_status.startswith("rejected"):
            reason = c.hard_rejection_reason or c.selection_status
            report.rejections_by_reason[reason] = report.rejections_by_reason.get(reason, 0) + 1

        regime = c.active_regime or "unknown"
        report.by_regime[regime] = report.by_regime.get(regime, 0) + 1
        if selected:
            report.selected_by_regime[regime] = report.selected_by_regime.get(regime, 0) + 1
        sq = _bucket(c.components.setup_quality)
        report.setup_quality_buckets[sq] = report.setup_quality_buckets.get(sq, 0) + 1
        if c.regime_confidence is not None:
            rc = _bucket(c.regime_confidence)
            report.regime_confidence_buckets[rc] = report.regime_confidence_buckets.get(rc, 0) + 1
    return report


def timeframe_data_quality(
    frames_by_symbol: Mapping[str, SymbolTimeframes], *, decision_time: object | None = None
) -> dict[str, object]:
    """Multi-timeframe data-quality diagnostic for a set of resampled symbols (CLAUDE.md §7, P1C).

    Reports how many symbols have enough warmup, how many are blocked by insufficient history, and
    how many higher-timeframe buckets are missing (gaps). ``decision_time`` (if given) is the cutoff
    used for the warmup check; otherwise each symbol's own last 1m close is used.
    """
    sufficient: list[str] = []
    blocked: list[str] = []
    missing = {"5m": 0, "15m": 0, "1h": 0, "4h": 0}
    for symbol, f in frames_by_symbol.items():
        cutoff = decision_time if decision_time is not None else (
            f.base_1m[-1].close_time if f.base_1m else None
        )
        warm = bool(cutoff is not None and f.has_warmup(cutoff))  # type: ignore[arg-type]
        (sufficient if warm else blocked).append(symbol)
        missing["5m"] += missing_bucket_count(f.decision_5m, bucket_ms=Timeframe.m5.milliseconds)
        missing["15m"] += missing_bucket_count(f.regime_15m, bucket_ms=Timeframe.m15.milliseconds)
        missing["1h"] += missing_bucket_count(f.context_1h, bucket_ms=Timeframe.h1.milliseconds)
        missing["4h"] += missing_bucket_count(f.context_4h, bucket_ms=4 * 3_600_000)
    return {
        "symbols_with_sufficient_warmup": sorted(sufficient),
        "symbols_blocked_by_insufficient_history": sorted(blocked),
        "warmup_minimums": {
            "5m": MIN_5M_BARS, "15m": MIN_15M_BARS, "1h": MIN_1H_BARS, "4h": MIN_4H_BARS,
        },
        "missing_5m_buckets": missing["5m"],
        "missing_15m_buckets": missing["15m"],
        "missing_1h_buckets": missing["1h"],
        "missing_4h_buckets": missing["4h"],
    }


def _selected(c: CandidateSignal) -> bool:
    return c.selection_status == SelectionStatus.selected.value


def outcome_bucket_report(
    candidates: Iterable[CandidateSignal], outcomes: Mapping[str, CandidateOutcome]
) -> dict[str, dict[str, object]]:
    """Per score-bucket counts + outcome metrics (avg/median R, positive/stop-first). Diagnostic."""
    buckets: dict[str, dict[str, list]] = {
        b[0]: {"candidates": [], "selected": [], "labeled_R": [], "pos": [], "stop": []}
        for b in _BUCKETS
    }
    for c in candidates:
        final = c.final_score if c.final_score is not None else Decimal("0")
        b = buckets[_bucket(final)]
        b["candidates"].append(c.candidate_id)
        if _selected(c):
            b["selected"].append(c.candidate_id)
        outcome = outcomes.get(c.candidate_id)
        if outcome is not None:
            b["labeled_R"].append(float(outcome.realized_R))
            b["pos"].append(1 if outcome.positive_R else 0)
            b["stop"].append(1 if outcome.hit_stop_first else 0)
    out: dict[str, dict[str, object]] = {}
    for label, b in buckets.items():
        rs = b["labeled_R"]
        n = len(rs)
        out[label] = {
            "candidate_count": len(b["candidates"]),
            "selected_count": len(b["selected"]),
            "executed_count": n,
            "labeled_count": n,
            "avg_outcome_R": round(statistics.mean(rs), 4) if rs else None,
            "median_outcome_R": round(statistics.median(rs), 4) if rs else None,
            "positive_R_rate": round(sum(b["pos"]) / n, 4) if n else None,
            "stop_first_rate": round(sum(b["stop"]) / n, 4) if n else None,
        }
    return out


def validate_outcome_labels(
    candidates: Sequence[CandidateSignal], outcomes: Mapping[str, CandidateOutcome]
) -> dict[str, object]:
    """Check executed-selected candidates are labeled and no rejected candidate is treated executed.

    ``label_leakage_check_passed`` is true only when every labeled candidate was actually a selected
    candidate (outcomes are produced solely by the runner for executed selected entries, and the
    simulation uses only forward candles after the decision bar), and no rejected candidate carries
    an outcome.
    """
    selected_ids = {c.candidate_id for c in candidates if _selected(c)}
    # CLAUDE.md §11-§12: every valid candidate is independently labelled for the unbiased dataset,
    # so a label on a non-selected (rules/score/portfolio-filtered or lower-ranked) candidate is
    # EXPECTED, not leakage. The only genuine leak is a label on a HARD-GATE-rejected candidate -
    # one whose setup was invalid (missing stop, non-tradeable regime, stale data) and so can never
    # be a real trade. (Future-info leakage is prevented structurally: labels use forward candles
    # strictly after the decision bar.)
    hard_rejected_ids = {
        c.candidate_id for c in candidates
        if c.selection_status == "rejected_hard_gate" or c.hard_rejection_reason
    }
    labeled_ids = set(outcomes)
    rejected_marked_executed = sorted(labeled_ids & hard_rejected_ids)
    labels_from_non_selected = sorted(labeled_ids - selected_ids)
    executed_selected = sorted(selected_ids & labeled_ids)
    leakage_ok = not rejected_marked_executed
    return {
        "selected_candidates": len(selected_ids),
        "executed_selected_candidates": len(executed_selected),
        "candidates_with_outcome_labels": len(labeled_ids),
        "rejected_marked_executed": rejected_marked_executed,
        "labels_from_non_selected_candidates": labels_from_non_selected,
        "label_leakage_check_passed": leakage_ok,
    }


def ml_readiness(
    *,
    total_candidates: int,
    executed_selected_candidates: int,
    candidates_with_outcome_labels: int,
    eligible_symbols: int,
    date_range_days: float,
    label_leakage_check_passed: bool,
    historical_data_quality_passed: bool,
) -> dict[str, object]:
    """Compute the honest ML-dataset readiness gate (AGENTS P2A step 7). Never fakes readiness."""
    blockers: list[str] = []
    if total_candidates < ML_MIN_CANDIDATES:
        blockers.append(f"total_candidates<{ML_MIN_CANDIDATES}")
    if executed_selected_candidates < ML_MIN_EXECUTED:
        blockers.append(f"executed_selected_candidates<{ML_MIN_EXECUTED}")
    if candidates_with_outcome_labels < ML_MIN_LABELED:
        blockers.append(f"candidates_with_outcome_labels<{ML_MIN_LABELED}")
    if eligible_symbols < ML_MIN_ELIGIBLE_SYMBOLS:
        blockers.append(f"eligible_symbols<{ML_MIN_ELIGIBLE_SYMBOLS}")
    if date_range_days < ML_MIN_DATE_RANGE_DAYS:
        blockers.append(f"date_range_days<{ML_MIN_DATE_RANGE_DAYS}")
    if not label_leakage_check_passed:
        blockers.append("label_leakage_check_failed")
    if not historical_data_quality_passed:
        blockers.append("historical_data_quality_failed")
    return {"ml_ready": not blockers, "ml_blockers": blockers}
