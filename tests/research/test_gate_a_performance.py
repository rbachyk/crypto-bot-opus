"""§14 backtest->paper performance evidence (CLAUDE.md §14) - report-only, never a blocker.

The candidate dataset report surfaces edge-after-costs metrics (profit factor, avg R, score-bucket
monotonicity, drawdown, single-symbol concentration) for the manual promotion review. They never
gate ML training - gate_a_passed stays dataset-readiness.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_trading_bot.execution.candidate_recorder import CandidateOutcome
from crypto_trading_bot.research.steps import (
    _max_single_symbol_profit_share,
    _performance_evidence,
    _score_bucket_monotone,
)

pytestmark = pytest.mark.unit


class _Trade:
    def __init__(self, symbol: str, net_pnl: str) -> None:
        self.symbol = symbol
        self.net_pnl = Decimal(net_pnl)


def test_score_bucket_monotone_top_beats_bottom() -> None:
    metrics = {"0.00-0.40": {"avg_outcome_R": -0.3}, "0.80-1.00": {"avg_outcome_R": 0.5}}
    assert _score_bucket_monotone(metrics) is True


def test_score_bucket_monotone_detects_inversion() -> None:
    metrics = {"0.00-0.40": {"avg_outcome_R": 0.5}, "0.80-1.00": {"avg_outcome_R": -0.2}}
    assert _score_bucket_monotone(metrics) is False


def test_score_bucket_monotone_none_without_enough_buckets() -> None:
    assert _score_bucket_monotone({"0.00-0.40": {"avg_outcome_R": 0.1}}) is None
    assert _score_bucket_monotone({"0.00-0.40": {"avg_outcome_R": None}}) is None


def test_single_symbol_share_undefined_without_net_profit() -> None:
    losing = [_Trade("BTCUSDT", "-1"), _Trade("ETHUSDT", "-2")]
    assert _max_single_symbol_profit_share(losing) is None
    assert _max_single_symbol_profit_share([]) is None


def test_single_symbol_share_flags_concentration() -> None:
    trades = [_Trade("BTCUSDT", "90"), _Trade("ETHUSDT", "10")]
    assert _max_single_symbol_profit_share(trades) == 90.0  # one symbol = 90% of net profit


def test_performance_evidence_is_report_only_and_self_describing() -> None:
    outcomes = {
        "a": CandidateOutcome(Decimal("0.2"), Decimal("0.5"), Decimal("0"), False, True, 3),
        "b": CandidateOutcome(Decimal("-0.1"), Decimal("0"), Decimal("-0.5"), True, False, 2),
    }
    buckets = {"0.0-0.4": {"avg_outcome_R": -0.1}, "0.8-1.0": {"avg_outcome_R": 0.3}}
    pe = _performance_evidence(None, outcomes, buckets)
    assert "gate_a_performance_passed" in pe and isinstance(pe["gate_a_performance_passed"], bool)
    assert pe["avg_R_labeled_dataset"] == round((0.2 - 0.1) / 2, 4)
    assert pe["score_bucket_monotone"] is True
    assert "report-only" in str(pe["note"]) and "NOT a blocker" in str(pe["note"])
    assert pe["thresholds"]["min_profit_factor"] == 1.15
