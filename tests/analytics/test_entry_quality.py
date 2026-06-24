"""Per-run entry-quality breakdown: per-module/regime metrics from capped + no-target outcomes."""

from __future__ import annotations

import pytest

from crypto_trading_bot.analytics.entry_quality import (
    CandidateRecord,
    entry_quality_breakdown,
    format_breakdown,
)

pytestmark = pytest.mark.unit


def _rec(mod: str, regime: str, capped: float, mfe: float, mae: float,
         nt: float, nt_mfe: float) -> CandidateRecord:
    return CandidateRecord(mod, regime, capped, mfe, mae, nt, nt_mfe)


def test_breakdown_groups_and_computes_the_eight_metrics() -> None:
    records = [
        # module A: 1 winner (+2R), 1 loser (-1R)
        _rec("A", "range", 2.0, 2.1, -0.3, 4.0, 4.5),   # winner
        _rec("A", "range", -1.0, 0.8, -1.0, -1.0, 0.8),  # loser (went +0.8R favourable first)
        # module B: 1 loser
        _rec("B", "trend_up", -1.0, 0.2, -1.0, -1.0, 0.2),
    ]
    out = entry_quality_breakdown(records)
    assert out["candidate_count"] == 3
    a = out["by_module"]["A"]
    assert a["n"] == 2
    assert a["win_pct"] == 50.0
    assert a["loser_mfe_r"] == 0.8       # the loser reached +0.8R before losing
    assert a["winner_mae_r"] == -0.3     # the winner's worst drawdown
    assert a["capped_exp_r"] == 0.5      # (2 - 1) / 2
    assert a["no_target_exp_r"] == 1.5   # (4 - 1) / 2
    assert a["no_target_win_pct"] == 50.0
    assert a["no_target_mfe_r"] == round((4.5 + 0.8) / 2, 4)
    # regime grouping is independent of module grouping
    assert out["by_regime"]["range"]["n"] == 2
    assert out["by_regime"]["trend_up"]["n"] == 1


def test_empty_group_and_modules_sorted_by_size() -> None:
    out = entry_quality_breakdown([])
    assert out["candidate_count"] == 0
    assert out["by_module"] == {}
    # larger module first
    recs = [_rec("big", "r", 1.0, 1.0, 0.0, 1.0, 1.0) for _ in range(3)]
    recs.append(_rec("small", "r", -1.0, 0.0, -1.0, -1.0, 0.0))
    out = entry_quality_breakdown(recs)
    assert list(out["by_module"]) == ["big", "small"]


def test_format_breakdown_renders_both_sections() -> None:
    text = format_breakdown(entry_quality_breakdown([_rec("A", "range", 1.0, 1.0, 0.0, 1.0, 1.0)]))
    assert "by_module" in text and "by_regime" in text and "A" in text
