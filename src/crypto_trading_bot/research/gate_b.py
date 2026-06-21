"""Gate B - paper -> shadow readiness evaluation (CLAUDE.md §14).

Aggregates the accumulated paper sessions for a run and reports whether the paper evidence is
sufficient to *consider* shadow promotion. It NEVER unlocks shadow/demo - the shadow workflow step
stays unimplemented; this only produces the evidence a human reviews.

Required (CLAUDE.md §14, Gate B):
* paper trades >= 100 (accumulated across sessions);
* no duplicate decisions;
* no-trade decisions logged;
* dashboard/API usable;
* scoring distributions remain ordered by buckets (reused from the run's candidate dataset report).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

PAPER_TRADES_MIN = 100


@dataclass
class GateBResult:
    passed: bool
    blockers: list[str]
    paper_trades_total: int
    sessions_recorded: int
    duplicate_decisions_total: int
    no_trade_decisions_total: int
    score_buckets_ordered: bool | None
    dashboard_api_usable: bool
    shadow_unlocked: bool  # always False in this phase - shadow stays locked

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "blockers": self.blockers,
            "paper_trades_total": self.paper_trades_total,
            "paper_trades_required": PAPER_TRADES_MIN,
            "sessions_recorded": self.sessions_recorded,
            "duplicate_decisions_total": self.duplicate_decisions_total,
            "no_trade_decisions_total": self.no_trade_decisions_total,
            "score_buckets_ordered": self.score_buckets_ordered,
            "dashboard_api_usable": self.dashboard_api_usable,
            "shadow_unlocked": self.shadow_unlocked,
        }


def evaluate_gate_b(
    sessions: Sequence[dict[str, object]],
    *,
    candidate_dataset_report: dict[str, object] | None = None,
    dashboard_api_usable: bool = True,
) -> GateBResult:
    """Evaluate Gate B over accumulated paper sessions. Never unlocks shadow/demo."""
    trades_total = sum(_int(s.get("trade_count")) for s in sessions)
    dup_total = sum(_int(s.get("duplicate_decisions")) for s in sessions)
    no_trade_total = sum(_int(s.get("no_trade_decisions")) for s in sessions)
    ordered = _score_buckets_ordered(candidate_dataset_report)

    blockers: list[str] = []
    if not sessions:
        blockers.append("no_paper_sessions_recorded")
    if trades_total < PAPER_TRADES_MIN:
        blockers.append(f"paper_trades_below_{PAPER_TRADES_MIN}")
    if dup_total > 0:
        blockers.append("duplicate_decisions_present")
    if no_trade_total <= 0:
        blockers.append("no_trade_decisions_not_logged")
    if ordered is None:
        blockers.append("score_bucket_ordering_unavailable")
    elif ordered is False:
        blockers.append("score_buckets_not_ordered")
    if not dashboard_api_usable:
        blockers.append("dashboard_api_not_usable")

    return GateBResult(
        passed=not blockers, blockers=blockers, paper_trades_total=trades_total,
        sessions_recorded=len(sessions), duplicate_decisions_total=dup_total,
        no_trade_decisions_total=no_trade_total, score_buckets_ordered=ordered,
        dashboard_api_usable=dashboard_api_usable, shadow_unlocked=False,
    )


def _score_buckets_ordered(report: dict[str, object] | None) -> bool | None:
    """True if the top score bucket's avg outcome R >= the bottom bucket's (monotone-ish).

    Reuses the run's ``candidate_dataset_report`` so Gate B does not recompute outcomes from paper.
    Returns None when there is not enough labelled bucket data to judge.
    """
    if not report:
        return None
    metrics = report.get("score_bucket_outcome_metrics")
    if not isinstance(metrics, dict):
        return None
    labelled: list[tuple[float, float]] = []
    for label, stats in metrics.items():
        if not isinstance(stats, dict):
            continue
        avg = stats.get("avg_outcome_R")
        if isinstance(avg, int | float):
            labelled.append((_bucket_lower(str(label)), float(avg)))
    if len(labelled) < 2:
        return None
    labelled.sort(key=lambda x: x[0])
    return labelled[-1][1] >= labelled[0][1]


def _bucket_lower(label: str) -> float:
    """Lower bound of a score-bucket label like ``0.6-0.8`` (for ordering)."""
    try:
        return float(label.split("-", 1)[0])
    except (ValueError, IndexError):
        return 0.0


def _int(value: object) -> int:
    return int(value) if isinstance(value, int | float) else 0
