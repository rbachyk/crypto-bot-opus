"""R9 promotion evidence: ranked selector must beat first-valid/random-valid + add router value.

The candidate dataset (all candidates with scores + independent labels) is turned into the §14/§15
backtest->paper promotion evidence: ranked-vs-baseline beats and scoring/router value-added. It is
report-only - it never blocks the dataset-readiness gate that unlocks ML.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.execution.candidate_recorder import CandidateOutcome
from crypto_trading_bot.research.promotion_gate import (
    MIN_PROMOTION_CYCLES,
    CandidateLabelRow,
    baseline_comparison,
)
from crypto_trading_bot.research.steps import _baseline_rows, _performance_evidence

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _separated_rows(n_cycles: int) -> list[CandidateLabelRow]:
    """Each cycle has a high-score winner (R +1) and a low-score loser (R -1).

    Candidate ids are ordered so the LOSER sorts first (``_a`` < ``_b``): the first-valid baseline
    then picks the loser and the ranked selector (highest score) clearly beats it.
    """
    rows: list[CandidateLabelRow] = []
    for i in range(n_cycles):
        cycle = (_T0 + timedelta(minutes=5 * i)).isoformat()
        rows.append(CandidateLabelRow(cycle, f"c{i:03d}_a", 0.10, -1.0, True))  # loser, sorts first
        rows.append(CandidateLabelRow(cycle, f"c{i:03d}_b", 0.90, +1.0, True))  # winner
    return rows


def test_ranked_selector_beats_baselines_and_adds_value() -> None:
    cmp = baseline_comparison(_separated_rows(40))
    assert cmp.cycles == 40
    assert cmp.ranked_mean_R == 1.0  # always picks the high-score winner
    assert cmp.first_valid_mean_R == -1.0  # always picks the first (loser)
    assert cmp.ranked_beats_first_valid is True
    assert cmp.ranked_beats_random_valid is True
    assert cmp.all_valid_mean_R == 0.0  # winners + losers average out
    assert cmp.selection_value_added_R == 1.0
    assert cmp.router_value_added_positive is True


def test_beats_require_enough_cycles() -> None:
    cmp = baseline_comparison(_separated_rows(MIN_PROMOTION_CYCLES - 1))
    assert cmp.ranked_mean_R == 1.0 and cmp.first_valid_mean_R == -1.0  # edge is visible...
    assert cmp.ranked_beats_first_valid is False  # ...but too few cycles to establish it
    assert cmp.ranked_beats_random_valid is False
    assert cmp.router_value_added_positive is False


def test_no_edge_when_scores_do_not_separate_outcomes() -> None:
    # Score is uncorrelated with R (winner/loser independent of score) -> no value added.
    rows: list[CandidateLabelRow] = []
    for i in range(40):
        cycle = (_T0 + timedelta(minutes=5 * i)).isoformat()
        rows.append(CandidateLabelRow(cycle, f"c{i:03d}_a", 0.90, 0.0, True))
        rows.append(CandidateLabelRow(cycle, f"c{i:03d}_b", 0.10, 0.0, True))
    cmp = baseline_comparison(rows)
    assert cmp.ranked_mean_R == 0.0 and cmp.all_valid_mean_R == 0.0
    assert cmp.selection_value_added_R == 0.0
    assert cmp.router_value_added_positive is False  # not strictly positive
    assert cmp.ranked_beats_first_valid is False


def test_random_valid_baseline_is_deterministic() -> None:
    rows = _separated_rows(40)
    first = baseline_comparison(rows).random_valid_mean_R
    assert first == baseline_comparison(rows).random_valid_mean_R


def test_all_valid_baseline_is_per_cycle_weighted_not_per_candidate() -> None:
    # One busy +1R cycle (10 candidates) + 29 sparse -1R cycles (1 each). Per-CANDIDATE weighting
    # would give (10-29)/39 = -0.487; the correct PER-CYCLE weighting gives (1-29)/30 = -0.933, so
    # a few busy cycles cannot inflate the "take any valid candidate" baseline.
    rows: list[CandidateLabelRow] = []
    for j in range(10):
        rows.append(CandidateLabelRow(_T0.isoformat(), f"busy_{j:02d}", 0.5, 1.0, True))
    for i in range(1, 30):
        cycle = (_T0 + timedelta(minutes=5 * i)).isoformat()
        rows.append(CandidateLabelRow(cycle, f"c{i:03d}", 0.5, -1.0, True))
    cmp = baseline_comparison(rows)
    assert cmp.cycles == 30
    assert cmp.all_valid_mean_R == round((1.0 + 29 * -1.0) / 30, 6)  # per-cycle, not -0.487


# --- integration: _baseline_rows + _performance_evidence --------------------


class _Cand:
    def __init__(self, cid: str, ts: datetime, score: str, *, reason: str | None = None,
                 status: str = "selected") -> None:
        self.candidate_id = cid
        self.timestamp = ts
        self.final_score = Decimal(score)
        self.hard_rejection_reason = reason
        self.selection_status = status


def _outcome(r: str) -> CandidateOutcome:
    return CandidateOutcome(Decimal(r), Decimal("0"), Decimal("0"), False, r.startswith("0"), 3)


def test_baseline_rows_exclude_unlabelled_and_hard_rejected() -> None:
    cands = [
        _Cand("ok", _T0, "0.7"),
        _Cand("no_label", _T0, "0.7"),
        _Cand("hard", _T0, "0.7", reason="weak_relative_strength"),
        _Cand("hard_status", _T0, "0.7", status="rejected_hard_gate"),
    ]
    outcomes = {"ok": _outcome("0.5"), "no_label_missing": _outcome("0.5"),
                "hard": _outcome("0.5"), "hard_status": _outcome("0.5")}
    rows = _baseline_rows(cands, outcomes)
    assert [r.candidate_id for r in rows] == ["ok"]  # only the labelled, hard-gate-passed candidate


def test_performance_evidence_includes_baseline_block() -> None:
    cands: list[object] = []
    outcomes: dict[str, object] = {}
    for i in range(40):
        ts = _T0 + timedelta(minutes=5 * i)
        cands.append(_Cand(f"c{i:03d}_a", ts, "0.10"))
        cands.append(_Cand(f"c{i:03d}_b", ts, "0.90"))
        outcomes[f"c{i:03d}_a"] = _outcome("-1.0")
        outcomes[f"c{i:03d}_b"] = _outcome("1.0")
    pe = _performance_evidence(None, outcomes, {}, recorded=cands)
    block = pe["baseline_comparison"]
    assert isinstance(block, dict)
    assert block["ranked_beats_first_valid"] is True
    assert block["router_value_added_positive"] is True
    assert "report-only" in str(pe["note"])
