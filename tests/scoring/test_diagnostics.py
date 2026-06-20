"""Score-bucket diagnostics: counts by bucket, selections, rejections, and gate percentages."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from crypto_trading_bot.scoring.diagnostics import score_bucket_report
from crypto_trading_bot.signals.candidates import CandidateSignal, SelectionStatus
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _cand(
    cid: str, *, rules: str, final: str, status: SelectionStatus, reason: str | None = None
) -> CandidateSignal:
    c = CandidateSignal(
        candidate_id=cid, timestamp=_T, symbol="AAAUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D("99"),
    )
    c.rules_score = D(rules)
    c.final_score = D(final)
    c.selection_status = status.value
    c.hard_rejection_reason = reason
    return c


def test_score_bucket_report_returns_expected_counts() -> None:
    candidates = [
        _cand("a", rules="0.70", final="0.70", status=SelectionStatus.selected),
        _cand("b", rules="0.64", final="0.64", status=SelectionStatus.skipped_lower_ranked),
        _cand("c", rules="0.55", final="0.55", status=SelectionStatus.rejected_by_rules),
        _cand("d", rules="0.30", final="0.30", status=SelectionStatus.rejected_hard_gate,
              reason="non_tradeable_regime"),
    ]
    report = score_bucket_report(candidates)
    assert report.total == 4
    assert report.by_bucket["0.66-0.75"] == 1  # candidate a
    assert report.by_bucket["0.62-0.66"] == 1  # candidate b
    assert report.by_bucket["0.50-0.62"] == 1  # candidate c
    assert report.by_bucket["0.00-0.40"] == 1  # candidate d
    assert report.selected_by_bucket.get("0.66-0.75") == 1
    # rules >= 0.62: a (0.70) and b (0.64) -> 2; final >= 0.66: only a -> 1.
    assert report.rules_above_gate == 2
    assert report.final_above_gate == 1
    assert report.rejections_by_reason == {
        "non_tradeable_regime": 1,
        "rejected_by_rules": 1,
    }


def test_empty_report_is_zeroed() -> None:
    report = score_bucket_report([])
    assert report.total == 0
    assert report.pct_rules_above_gate == 0.0 and report.pct_final_above_gate == 0.0
