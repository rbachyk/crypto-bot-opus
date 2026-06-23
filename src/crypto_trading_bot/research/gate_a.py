"""Gate A - Data & Candidate Evidence Gate (P2E).

Gate A here is the *pre-ML dataset-readiness* gate. It does not decide whether ML will help; it
proves the dataset is substantial and clean enough to even *attempt* ML later. It is computed
deterministically from the evidence already produced by the implemented steps (data validation,
universe selection, multi-timeframe build, candidate generation / dataset evidence gate). ML
training stays locked unless this gate passes *and* the ML-readiness gate reports ``ml_ready ==
true``.

SCOPE / honest boundary (CLAUDE.md §14, §19): this gate intentionally checks only **dataset**
criteria (coverage, counts, leakage, data quality). It does NOT yet enforce the §14 *performance*
thresholds for backtest->paper promotion - OOS profit factor >= 1.15, OOS avg R >= 0.05R, strict
top>middle>bottom score-bucket monotonicity, max drawdown <= 12%, and no single symbol > 35% of net
profit. Those require executed-trade PnL evidence and a manual review, and remain a separate,
not-yet-automated promotion gate. A passing ``gate_a_passed`` therefore means "the dataset is ready
to train on", never "the strategy has demonstrated edge after costs".

Pure function, no I/O, no exchange calls.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# Each criterion: key, human label, and a predicate over the merged evidence values.
MIN_ELIGIBLE_SYMBOLS = 50
REQUIRED_UNIVERSE_SIZE = 50
MIN_DATE_RANGE_DAYS = 30
MIN_TOTAL_CANDIDATES = 3000
MIN_EXECUTED_CANDIDATES = 300
MIN_LABELED_CANDIDATES = 300


@dataclass
class GateACriterion:
    key: str
    passed: bool
    actual: object
    requirement: str


@dataclass
class GateAResult:
    passed: bool
    criteria: list[GateACriterion]

    @property
    def blockers(self) -> list[str]:
        return [c.key for c in self.criteria if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_a_passed": self.passed,
            "gate_a_blockers": self.blockers,
            "gate_a_summary": {
                c.key: {"passed": c.passed, "actual": c.actual, "requirement": c.requirement}
                for c in self.criteria
            },
        }


def _num(values: Mapping[str, Any], key: str) -> float:
    raw = values.get(key)
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


_REPORT_EVIDENCE_KEYS = (
    "historical_data_quality_passed", "eligible_symbols", "selected_universe_size",
    "date_range_days", "total_candidates", "executed_selected_candidates",
    "candidates_with_outcome_labels", "label_leakage_check_passed",
    "timeframe_data_quality_passed",
)


def gate_a_report(
    values: Mapping[str, Any], *, created_at: str, source_artifacts: list[str]
) -> dict[str, Any]:
    """The standalone, persistable Gate A report (the values it judged + verdict + provenance)."""
    result = evaluate_gate_a(values)
    report: dict[str, Any] = {
        "gate_a_passed": result.passed,
        "gate_a_blockers": result.blockers,
    }
    for key in _REPORT_EVIDENCE_KEYS:
        report[key] = values.get(key)
    report["created_at"] = created_at
    report["source_artifacts"] = source_artifacts
    return report


def evaluate_gate_a(values: Mapping[str, Any]) -> GateAResult:
    """Evaluate Gate A from merged evidence (``run.gate_results`` or a candidate report)."""
    eligible = _num(values, "eligible_symbols")
    universe = _num(values, "selected_universe_size")
    days = _num(values, "date_range_days")
    total = _num(values, "total_candidates")
    executed = _num(values, "executed_selected_candidates")
    labeled = _num(values, "candidates_with_outcome_labels")
    criteria = [
        GateACriterion(
            "historical_data_quality_passed",
            bool(values.get("historical_data_quality_passed")),
            bool(values.get("historical_data_quality_passed")), "== true",
        ),
        GateACriterion(
            "eligible_symbols", eligible >= MIN_ELIGIBLE_SYMBOLS, eligible,
            f">= {MIN_ELIGIBLE_SYMBOLS}",
        ),
        GateACriterion(
            "selected_universe_size", universe == REQUIRED_UNIVERSE_SIZE, universe,
            f"== {REQUIRED_UNIVERSE_SIZE}",
        ),
        GateACriterion(
            "date_range_days", days >= MIN_DATE_RANGE_DAYS, days, f">= {MIN_DATE_RANGE_DAYS}"
        ),
        GateACriterion(
            "total_candidates", total >= MIN_TOTAL_CANDIDATES, total, f">= {MIN_TOTAL_CANDIDATES}"
        ),
        GateACriterion(
            "executed_selected_candidates", executed >= MIN_EXECUTED_CANDIDATES, executed,
            f">= {MIN_EXECUTED_CANDIDATES}",
        ),
        GateACriterion(
            "candidates_with_outcome_labels", labeled >= MIN_LABELED_CANDIDATES, labeled,
            f">= {MIN_LABELED_CANDIDATES}",
        ),
        GateACriterion(
            "label_leakage_check_passed", bool(values.get("label_leakage_check_passed")),
            bool(values.get("label_leakage_check_passed")), "== true",
        ),
        GateACriterion(
            "timeframe_data_quality_passed", bool(values.get("timeframe_data_quality_passed")),
            bool(values.get("timeframe_data_quality_passed")), "== true",
        ),
    ]
    return GateAResult(passed=all(c.passed for c in criteria), criteria=criteria)
