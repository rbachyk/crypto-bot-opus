"""Timeframe data-quality diagnostic + offline candidate-dataset export (P1C)."""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.data.timeframes import SymbolTimeframes, build_timeframes
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.scoring.diagnostics import timeframe_data_quality

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _1m(symbol: str, n: int) -> list[Kline]:
    return [
        Kline(
            exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
            open_time=_T0 + timedelta(minutes=i), close_time=_T0 + timedelta(minutes=i + 1),
            open=D("100"), high=D("100.1"), low=D("99.9"), close=D("100"),
            volume=D("1"), turnover=D("100"),
        )
        for i in range(n)
    ]


def test_timeframe_data_quality_reports_warmup_and_missing_buckets() -> None:
    frames = build_timeframes({"SHORTUSDT": _1m("SHORTUSDT", 300)})  # well under warmup
    quality = timeframe_data_quality(frames)
    assert quality["symbols_with_sufficient_warmup"] == []
    assert quality["symbols_blocked_by_insufficient_history"] == ["SHORTUSDT"]
    for tf in ("5m", "15m", "1h", "4h"):
        assert f"missing_{tf}_buckets" in quality
    assert quality["warmup_minimums"]["4h"] == 30


def test_timeframe_data_quality_marks_a_warmed_symbol() -> None:
    # 7300 1m bars satisfy every warmup minimum (the 4h>=30 -> 7200 1m is the binding one).
    frames = {"LONGUSDT": SymbolTimeframes.from_1m(_1m("LONGUSDT", 7300))}
    quality = timeframe_data_quality(frames)
    assert quality["symbols_with_sufficient_warmup"] == ["LONGUSDT"]
    assert quality["symbols_blocked_by_insufficient_history"] == []


def test_candidate_dataset_cli_exports_csv(tmp_path: Path) -> None:
    from scripts.run_candidate_dataset import main

    out = tmp_path / "candidates.csv"
    # >= 7300 1m bars so the 4h regime warms and the alpha modules can generate real candidates
    # (P2J canonical generation; no always-long fabrication).
    rc = main(["--bars", "8000", "--symbols", "AAAUSDT,BBBUSDT", "--output", str(out)])
    assert rc == 0 and out.exists()
    with out.open() as fh:
        rows = list(csv.DictReader(fh))
    assert rows  # candidates were generated and exported
    assert "always_long" not in {r["strategy_module"] for r in rows}
    header = rows[0].keys()
    # The export carries regime, setup, score, and rejection fields (offline, no exchange calls).
    for col in (
        "active_regime", "regime_confidence", "setup_quality", "rules_score",
        "selection_status", "hard_rejection_reason", "trend_score",
    ):
        assert col in header
    # Canonical generation: the alpha modules produce candidates (long + short), not always-long.
    modules = {r["strategy_module"] for r in rows}
    assert modules <= {
        "relative_strength_pullback", "compression_breakout_ranked", "failed_breakout_trap",
    }
    assert {r["direction"] for r in rows} & {"long", "short"}
