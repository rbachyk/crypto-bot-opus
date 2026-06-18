"""Carry scan ranking: descending by metric, missing-key rows sink to the bottom."""

from __future__ import annotations

from scripts.run_carry_scan import rank_rows


def test_rank_descending_by_key() -> None:
    rows = [
        {"symbol": "A", "excess_over_risk_free": "0.01"},
        {"symbol": "B", "excess_over_risk_free": "0.05"},
        {"symbol": "C", "excess_over_risk_free": "-0.02"},
    ]
    ranked = rank_rows(rows, key="excess_over_risk_free")
    assert [r["symbol"] for r in ranked] == ["B", "A", "C"]


def test_missing_or_errored_rows_sink_to_bottom() -> None:
    rows = [
        {"symbol": "GOOD", "funding_net_annualized": "0.08"},
        {"symbol": "ERR", "error": "only 0 funding settlements"},
        {"symbol": "MID", "funding_net_annualized": "0.03"},
    ]
    ranked = rank_rows(rows, key="funding_net_annualized")
    assert ranked[0]["symbol"] == "GOOD"
    assert ranked[1]["symbol"] == "MID"
    assert ranked[-1]["symbol"] == "ERR"  # no key → bottom
