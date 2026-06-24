"""R7-part-2: directional-efficiency label + offline regime-confidence overlay walk-forward gate.

Candidate generation labels every candidate with a forward directional-efficiency value; ML training
trains the bounded ±0.10 overlay on those labels and ENABLES it (writes its artifact) only when its
out-of-sample predicted-adjustment buckets are strictly monotone in realised efficiency. Artifact
presence == enabled, so the overlay stays disabled by default (CLAUDE.md §10) until the gate passes.
"""

from __future__ import annotations

import csv
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.candidate_recorder import ListCandidateSink
from crypto_trading_bot.regime.ml_confidence import (
    MAX_CONFIDENCE_ADJUSTMENT,
    REGIME_CONFIDENCE_FEATURES,
    RegimeConfidenceScorer,
)
from crypto_trading_bot.research.canonical_pipeline import (
    REGIME_CONFIDENCE_MODEL_FILE,
    load_regime_confidence_scorer,
)
from crypto_trading_bot.research.steps import (
    _CSV_COLUMNS,
    REGIME_CONFIDENCE_MIN_LABELED_ROWS,
    _directional_efficiency_by_candidate,
    _export_csv,
    _train_regime_confidence_overlay,
)
from crypto_trading_bot.signals.candidates import (
    CandidateSignal,
    ScoreComponents,
    SelectionStatus,
)
from crypto_trading_bot.strategies.base import SignalType

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _candle(i: int, close: float) -> Kline:
    t = _T0 + timedelta(minutes=i)
    c = Decimal(str(close))
    return Kline(
        exchange=Exchange.bybit, symbol="BTCUSDT", timeframe=Timeframe.m1,
        open_time=t, close_time=t + timedelta(minutes=1),
        open=c, high=c * Decimal("1.001"), low=c * Decimal("0.999"), close=c, volume=Decimal("1"),
    )


def _candidate() -> CandidateSignal:
    return CandidateSignal(
        candidate_id="c1", timestamp=_T0, symbol="BTCUSDT", strategy_module="m",
        direction=SignalType.long, entry_reference_price=Decimal("100"), stop_loss=Decimal("98"),
        take_profit=Decimal("106"), planned_rr=Decimal("3"), risk_distance_pct=Decimal("0.02"),
        rules_score=Decimal("0.6"), components=ScoreComponents(),
        selection_status=SelectionStatus.selected.value,
        active_regime="trend_up", regime_confidence=Decimal("0.7"),
        regime_scores={
            "trend_up": "0.8", "trend_down": "0.1", "range": "0.05",
            "breakout_expansion": "0.03", "no_trade_chop": "0.02",
        },
    )


# --- directional-efficiency label -------------------------------------------


def test_directional_efficiency_label_is_assigned_for_a_clean_trend() -> None:
    sink = ListCandidateSink()
    sink.record(_candidate())
    # A steadily rising series after the decision bar -> high (clean) forward efficiency.
    candles = {"BTCUSDT": [_candle(i, 100.0 + i) for i in range(1, 80)]}
    labels = _directional_efficiency_by_candidate(sink, candles)
    assert "c1" in labels and 0.0 <= labels["c1"] <= 1.0
    assert labels["c1"] > 0.8  # near-monotone climb is almost perfectly efficient


def test_directional_efficiency_is_none_without_enough_forward_bars() -> None:
    sink = ListCandidateSink()
    sink.record(_candidate())
    # Only ~10 forward 1m candles -> fewer than 3 closed 5m bars -> unlabelled (no lookahead pad).
    candles = {"BTCUSDT": [_candle(i, 100.0 + i) for i in range(1, 11)]}
    assert _directional_efficiency_by_candidate(sink, candles) == {}


def test_export_csv_writes_overlay_feature_and_label_columns(tmp_path: Path) -> None:
    for col in ("trend_up_score", "trend_down_score", "directional_efficiency"):
        assert col in _CSV_COLUMNS
    sink = ListCandidateSink()
    sink.record(_candidate())
    path = tmp_path / "candidate_events.csv"
    _export_csv(sink, path, directional_efficiency={"c1": 0.73})
    row = next(iter(csv.DictReader(path.open())))
    assert row["trend_up_score"] == "0.8"
    assert row["trend_down_score"] == "0.1"
    assert row["directional_efficiency"] == "0.73"


# --- overlay walk-forward training gate -------------------------------------


def _rows(n: int, *, efficiency_fn) -> list[dict[str, str]]:  # type: ignore[no-untyped-def]
    """n decision rows (increasing decision time) with overlay features + an efficiency label."""
    rng = random.Random(7)
    out: list[dict[str, str]] = []
    for i in range(n):
        feats = {f: rng.random() for f in REGIME_CONFIDENCE_FEATURES}
        ts = (_T0 + timedelta(minutes=5 * i)).isoformat()
        out.append({
            **{k: str(v) for k, v in feats.items()},
            "timestamp": ts,
            "directional_efficiency": str(efficiency_fn(feats)),
        })
    return out


def test_overlay_enabled_and_saved_when_oos_buckets_are_monotone(tmp_path: Path) -> None:
    # Efficiency tracks trend_up_score -> the model's nudge orders OOS efficiency -> calibrated.
    rows = _rows(450, efficiency_fn=lambda f: min(1.0, max(0.0, f["trend_up_score"])))
    report = _train_regime_confidence_overlay(rows, tmp_path)
    assert report["enabled"] is True
    assert report["oos_efficiency_buckets_ordered"] is True
    assert (tmp_path / REGIME_CONFIDENCE_MODEL_FILE).is_file()  # artifact written == enabled


def test_overlay_disabled_and_not_saved_when_label_is_uninformative(tmp_path: Path) -> None:
    # A constant label cannot be ordered into strictly monotone buckets -> overlay stays disabled.
    rows = _rows(450, efficiency_fn=lambda f: 0.5)
    report = _train_regime_confidence_overlay(rows, tmp_path)
    assert report["enabled"] is False
    assert not (tmp_path / REGIME_CONFIDENCE_MODEL_FILE).exists()  # disabled -> no artifact


def test_overlay_disabled_with_too_few_labeled_rows(tmp_path: Path) -> None:
    rows = _rows(REGIME_CONFIDENCE_MIN_LABELED_ROWS - 1,
                 efficiency_fn=lambda f: f["trend_up_score"])
    report = _train_regime_confidence_overlay(rows, tmp_path)
    assert report["enabled"] is False
    assert report["reason"] == "insufficient_labeled_rows"
    assert not (tmp_path / REGIME_CONFIDENCE_MODEL_FILE).exists()


# --- gated loader (artifact presence == enabled) ----------------------------


def test_loader_returns_none_when_overlay_artifact_absent(tmp_path: Path) -> None:
    assert load_regime_confidence_scorer(tmp_path) is None


def test_loader_returns_scorer_after_a_passing_run(tmp_path: Path) -> None:
    rows = _rows(450, efficiency_fn=lambda f: min(1.0, max(0.0, f["trend_up_score"])))
    _train_regime_confidence_overlay(rows, tmp_path)
    scorer = load_regime_confidence_scorer(tmp_path)
    assert isinstance(scorer, RegimeConfidenceScorer)
    adj = scorer.adjustment({f: 0.5 for f in REGIME_CONFIDENCE_FEATURES})
    assert -MAX_CONFIDENCE_ADJUSTMENT <= adj <= MAX_CONFIDENCE_ADJUSTMENT


def test_loader_degrades_to_none_on_a_corrupt_artifact(tmp_path: Path) -> None:
    (tmp_path / REGIME_CONFIDENCE_MODEL_FILE).write_bytes(b"not a pickle")
    assert load_regime_confidence_scorer(tmp_path) is None
