"""ML signal-quality model (CLAUDE.md §12, R6) — offline candidate-quality scorer.

Answers one question for an ALREADY-generated candidate: *is this candidate worth portfolio risk
compared with the others available now?* It predicts three quantities from the candidate's
decision-time snapshot and blends them into the ML sub-score:

* ``expected_R``            — HistGradientBoostingRegressor on realised R (after costs);
* ``probability_positive_R``— HistGradientBoostingClassifier on the positive-R label;
* ``probability_stop_first``— HistGradientBoostingClassifier on the stop-first label.

Training is **offline** only (a research workflow step / script), on per-candidate snapshots — never
during paper/demo/live and never on raw candles. The model NEVER creates trades, never emits
buy/sell signals, and cannot bypass the deterministic rules/risk gates: it only feeds
:class:`~crypto_trading_bot.scoring.hybrid_score.MLScores`, and ``hybrid_score`` already forbids ML
from lifting a candidate whose ``rules_score`` is below the gate (CLAUDE.md §12, §19-20).
"""

from __future__ import annotations

import pickle
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    HistGradientBoostingRegressor,
)

from crypto_trading_bot.scoring.hybrid_score import MLScores
from crypto_trading_bot.signals.candidates import CandidateSignal

# Numeric candidate-snapshot features available in the candidate dataset (decision-time only).
SIGNAL_QUALITY_FEATURES: tuple[str, ...] = (
    "risk_R", "rr_planned", "regime_confidence",
    "trend_score", "range_score", "breakout_score", "chop_score",
    "relative_strength_rank_1h", "relative_strength_rank_4h",
    "volume_rank", "liquidity_rank", "volatility_percentile",
    "setup_quality", "rules_score",
)

# Exact §12 model defaults.
_HGB_KW: dict[str, Any] = {
    "max_iter": 300, "learning_rate": 0.05, "max_leaf_nodes": 31,
    "l2_regularization": 0.1, "random_state": 42,
}

MODEL_VERSION = "signal_quality_v1"
FEATURE_SET_VERSION = "candidate_snapshot_v1"


@dataclass
class SignalQualityModel:
    """Three trained HistGradientBoosting models + the feature order, with predict/persist."""

    expected_r: HistGradientBoostingRegressor
    positive_r: HistGradientBoostingClassifier
    stop_first: HistGradientBoostingClassifier
    features: tuple[str, ...]
    n_train: int

    @classmethod
    def train(
        cls,
        rows: Sequence[Mapping[str, object]],
        *,
        features: tuple[str, ...] = SIGNAL_QUALITY_FEATURES,
    ) -> SignalQualityModel:
        """Train on labelled candidate rows (those with an ``outcome_R``). Deterministic.

        Each row is a candidate snapshot; labels are ``outcome_R`` (expected R), ``positive_R``,
        and ``hit_stop_first``. Raises if there are too few labelled rows or only one class.
        """
        labelled = [r for r in rows if _num(r.get("outcome_R")) is not None]
        if len(labelled) < 2:
            raise ValueError("need at least 2 labelled candidate rows to train")
        x = _matrix(labelled, features)
        y_r = np.array([float(_num(r.get("outcome_R")) or 0.0) for r in labelled])
        y_pos = np.array([1 if _truthy(r.get("positive_R")) else 0 for r in labelled])
        y_stop = np.array([1 if _truthy(r.get("hit_stop_first")) else 0 for r in labelled])

        reg = HistGradientBoostingRegressor(**_HGB_KW).fit(x, y_r)
        pos = _fit_classifier(x, y_pos)
        stop = _fit_classifier(x, y_stop)
        return cls(
            expected_r=reg, positive_r=pos, stop_first=stop,
            features=tuple(features), n_train=len(labelled),
        )

    def predict(self, feat: Mapping[str, object]) -> MLScores:
        """Predict :class:`MLScores` for one candidate's feature mapping."""
        x = _matrix([feat], self.features)
        exp = float(self.expected_r.predict(x)[0])
        return MLScores(
            expected_R=_dec(exp),
            probability_positive_R=_dec(_proba1(self.positive_r, x)),
            probability_stop_first=_dec(_proba1(self.stop_first, x)),
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pickle.dumps(self))

    @classmethod
    def load(cls, path: Path) -> SignalQualityModel:
        obj = pickle.loads(path.read_bytes())  # our own artifact, never untrusted input
        if not isinstance(obj, cls):
            raise TypeError("artifact is not a SignalQualityModel")
        return obj


def candidate_features(candidate: CandidateSignal) -> dict[str, float]:
    """Decision-time feature mapping for a live candidate (same columns the dataset trains on)."""
    scores = candidate.regime_scores or {}
    return {
        "risk_R": _f(candidate.risk_distance_pct),
        "rr_planned": _f(candidate.planned_rr),
        "regime_confidence": _f(candidate.regime_confidence),
        "trend_score": _f(scores.get("trend_up")),
        "range_score": _f(scores.get("range")),
        "breakout_score": _f(scores.get("breakout_expansion")),
        "chop_score": _f(scores.get("no_trade_chop")),
        "relative_strength_rank_1h": _f(candidate.relative_strength_rank_1h),
        "relative_strength_rank_4h": _f(candidate.relative_strength_rank_4h),
        "volume_rank": _f(candidate.volume_rank),
        "liquidity_rank": _f(candidate.liquidity_rank),
        "volatility_percentile": _f(candidate.volatility_percentile),
        "setup_quality": _f(candidate.components.setup_quality),
        "rules_score": _f(candidate.rules_score),
    }


class SignalQualityScorer:
    """MLScorer adapter (CLAUDE.md §12): trained model + candidate -> MLScores. Advisory only.

    Returned scores feed ``hybrid_score``, which still forbids ML from rescuing a weak rules score.
    """

    def __init__(self, model: SignalQualityModel) -> None:
        self.model = model

    def score(self, candidate: CandidateSignal) -> MLScores | None:
        return self.model.predict(candidate_features(candidate))


def _f(value: object) -> float:
    return _num(value) or 0.0


class _ConstantClassifier:
    """Fallback when a label has a single class: always returns that class's probability."""

    def __init__(self, value: int) -> None:
        self._value = float(value)

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        col1 = np.full((len(x), 1), self._value)
        return np.hstack([1.0 - col1, col1])


def _fit_classifier(
    x: np.ndarray, y: np.ndarray
) -> HistGradientBoostingClassifier | _ConstantClassifier:
    # A single-class column can't train a classifier; fall back to its constant probability.
    if len(np.unique(y)) < 2:
        return _ConstantClassifier(int(y[0]) if len(y) else 0)
    return HistGradientBoostingClassifier(**_HGB_KW).fit(x, y)


def _proba1(model: Any, x: np.ndarray) -> float:
    proba = model.predict_proba(x)[0]
    return float(proba[1]) if len(proba) > 1 else float(proba[0])


def _matrix(rows: Sequence[Mapping[str, object]], features: Sequence[str]) -> np.ndarray:
    return np.array(
        [[float(_num(r.get(f)) or 0.0) for f in features] for r in rows], dtype=float
    )


def _num(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "t", "yes")
    return bool(value)


def _dec(value: float) -> Decimal:
    return Decimal(str(round(value, 6)))
