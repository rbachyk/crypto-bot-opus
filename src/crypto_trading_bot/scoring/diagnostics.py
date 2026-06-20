"""Threshold diagnostics for candidate scores (CLAUDE.md §11; AGENTS P1A step 5).

This is a **diagnostic**, not an optimiser. It summarises where candidate scores fall relative to
the fixed ``rules_score >= 0.62`` / ``final_score >= 0.66`` thresholds so a human can judge whether
those thresholds are *usable* on real data - never to fit them to PnL. Nothing here reads trade
outcomes; it only counts scores, buckets, selections, and rejection reasons.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from crypto_trading_bot.scoring.hybrid_score import RULES_GATE
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus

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
