"""§14 backtest->paper performance evidence (CLAUDE.md §14) - report-only, never a blocker.

The candidate dataset report surfaces edge-after-costs metrics (profit factor, avg R, score-bucket
monotonicity, drawdown, single-symbol concentration) for the manual promotion review. They never
gate ML training - gate_a_passed stays dataset-readiness.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from crypto_trading_bot.backtest.models import BacktestTrade, ExitReason
from crypto_trading_bot.execution.candidate_recorder import CandidateOutcome
from crypto_trading_bot.research.steps import (
    _max_single_symbol_profit_share,
    _performance_evidence,
    _score_bucket_monotone,
)

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


class _Trade:
    def __init__(self, symbol: str, net_pnl: str) -> None:
        self.symbol = symbol
        self.net_pnl = Decimal(net_pnl)


def _bt_trade(net_pnl: str) -> BacktestTrade:
    net = Decimal(net_pnl)
    return BacktestTrade(
        symbol="X", timeframe="5m", side="long", entry_time=_T0, exit_time=_T0,
        entry_price=Decimal("100"), exit_price=Decimal("100"), quantity=Decimal("1"),
        stop_loss=Decimal("98"), take_profit=Decimal("104"), gross_pnl=net,
        fees=Decimal("0"), slippage_cost=Decimal("0"), spread_cost=Decimal("0"), net_pnl=net,
        initial_risk=Decimal("1"), r_multiple=net, planned_rr=Decimal("2"),
        realized_rr=Decimal("0"), bars_held=1, exit_reason=ExitReason.take_profit, ambiguous=False,
    )


class _Run:
    def __init__(self, *net_pnls: str, starting_equity: str = "100") -> None:
        self.trades = [_bt_trade(p) for p in net_pnls]
        self.starting_equity = Decimal(starting_equity)


def test_max_drawdown_is_reported_in_percent_not_fraction() -> None:
    # Equity 100 -> 50 is a 50% drawdown; the §14 check + report must read 50.0, not the 0.5
    # fraction compute_metrics returns (else a 100% blow-up would pass the <= 12% gate).
    pe = _performance_evidence(_Run("-50"), {}, {})
    assert pe["executed_max_drawdown_pct"] == 50.0
    assert pe["gate_a_performance_passed"] is False  # 50% > 12% drawdown ceiling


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
