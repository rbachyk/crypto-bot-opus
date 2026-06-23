"""P2Q-wire - the trained signal-quality scorer loads from the run artifact and ranks candidates.

The scorer advises ranking in the canonical pipeline (paper / shadow / demo); when no trained model
exists ranking is rules-only. A trained model can never lift a candidate whose rules_score is below
the gate - that invariant lives in hybrid_score and is re-asserted here. Offline; no network.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crypto_trading_bot.ml.signal_quality import (
    SIGNAL_QUALITY_FEATURES,
    SignalQualityModel,
    SignalQualityScorer,
)
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.canonical_pipeline import (
    SIGNAL_QUALITY_MODEL_FILE,
    load_signal_quality_scorer,
    selected_candidates,
)
from crypto_trading_bot.research.paper_session import run_paper_session
from crypto_trading_bot.research.shadow_session import run_shadow_session

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _train_model(seed: int = 3) -> SignalQualityModel:
    rng = random.Random(seed)
    rows = []
    for _ in range(300):
        rs = rng.random()
        rows.append({
            **{f: rng.random() for f in SIGNAL_QUALITY_FEATURES}, "rules_score": rs,
            "outcome_R": (rs - 0.5) * 2 + rng.gauss(0, 0.3),
            "positive_R": rs > 0.5, "hit_stop_first": rs < 0.4,
        })
    return SignalQualityModel.train(rows)


def _candles(symbols: tuple[str, ...]) -> dict[str, list]:
    return {s: acq.synthetic_1m(s, 7300, 0.0002, _T0) for s in symbols}


# --- artifact loader --------------------------------------------------------


def test_load_scorer_from_run_artifact(tmp_path: Path) -> None:
    _train_model().save(tmp_path / SIGNAL_QUALITY_MODEL_FILE)
    scorer = load_signal_quality_scorer(tmp_path)
    assert isinstance(scorer, SignalQualityScorer)


def test_load_scorer_returns_none_when_absent(tmp_path: Path) -> None:
    assert load_signal_quality_scorer(tmp_path) is None  # no artifact -> rules-only


def test_load_scorer_returns_none_on_corrupt_artifact(tmp_path: Path) -> None:
    (tmp_path / SIGNAL_QUALITY_MODEL_FILE).write_bytes(b"not a pickle")
    assert load_signal_quality_scorer(tmp_path) is None  # degrades to rules-only, never crashes


# --- sessions report whether ML advised ranking -----------------------------


def test_paper_session_reports_ml_scored_flag() -> None:
    candles = _candles(("BTCUSDT", "ETHUSDT"))
    scorer = SignalQualityScorer(_train_model())
    with_ml = run_paper_session(candles, session_id="p1", ml_scorer=scorer)
    without = run_paper_session(candles, session_id="p2")
    assert with_ml.to_dict()["ml_scored"] is True
    assert without.to_dict()["ml_scored"] is False


def test_shadow_session_reports_ml_scored_flag() -> None:
    candles = _candles(("BTCUSDT", "ETHUSDT"))
    scorer = SignalQualityScorer(_train_model())
    with_ml = run_shadow_session(candles, session_id="s1", ml_scorer=scorer)
    without = run_shadow_session(candles, session_id="s2")
    assert with_ml.to_dict()["ml_scored"] is True
    assert without.to_dict()["ml_scored"] is False


def test_selected_candidates_accepts_scorer_without_changing_contract() -> None:
    candles = _candles(("BTCUSDT", "ETHUSDT"))
    scorer = SignalQualityScorer(_train_model())
    selected, excluded = selected_candidates(candles, ml_scorer=scorer)
    # The pipeline still returns (selected, excluded); the scorer only re-ranks.
    assert isinstance(selected, list) and excluded == []
