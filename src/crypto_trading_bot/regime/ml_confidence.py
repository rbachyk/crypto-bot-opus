"""RegimeMLConfidenceV1 - bounded ML confidence overlay for the regime router (CLAUDE.md §10, R7).

This is an **auxiliary** model. It may nudge the router's deterministic ``regime_confidence`` by at
most ``±MAX_CONFIDENCE_ADJUSTMENT`` (0.10) for calibration; it can do nothing else. Per §10 it:

* receives past/current features only (the router's scores + dwell + flip count + the deterministic
  confidence) - never future data at inference;
* cannot change the active regime (the router decides that before the overlay runs);
* cannot convert a no-trade regime to a tradeable one (the router only applies it to a settled
  tradeable regime);
* cannot bypass any transition / min-dwell / stale-data / liquidity / spread / risk / emergency gate
  (those run in the router/risk layers, independent of the confidence number);
* is **disabled by default** - with no model injected the adjustment is exactly 0.0 - until a
  walk-forward evaluation justifies enabling it.

Training is offline only (research), on historical windows. The model predicts the forward
*directional efficiency* over the next ``DIRECTIONAL_EFFICIENCY_HORIZON_5M`` closed 5m bars; a
higher predicted efficiency nudges confidence up, a lower one nudges it down, always within ±0.10.
"""

from __future__ import annotations

import pickle
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.regime import features as feat

# §10: the overlay may move confidence by at most this much, in either direction.
MAX_CONFIDENCE_ADJUSTMENT = 0.10

# Forward window for the directional-efficiency label (closed 5m bars).
DIRECTIONAL_EFFICIENCY_HORIZON_5M = 12

# Numeric features the overlay sees (all past/current; no future data).
REGIME_CONFIDENCE_FEATURES: tuple[str, ...] = (
    "trend_up_score", "trend_down_score", "range_score", "breakout_score", "chop_score",
    "regime_confidence", "regime_dwell_bars", "regime_flip_count_1h",
)

# Exact §12-family HistGradientBoosting defaults (shared with the signal-quality model).
_HGB_KW: dict[str, object] = {
    "max_iter": 300, "learning_rate": 0.05, "max_leaf_nodes": 31,
    "l2_regularization": 0.1, "random_state": 42,
}

MODEL_VERSION = "regime_confidence_v1"


def regime_confidence_features(
    *,
    trend_up: float,
    trend_down: float,
    range_score: float,
    breakout: float,
    chop: float,
    confidence: float,
    dwell_bars: int,
    flip_count_1h: int,
) -> dict[str, float]:
    """Overlay feature mapping from the router's current scores + state (all past/current)."""
    return {
        "trend_up_score": float(trend_up),
        "trend_down_score": float(trend_down),
        "range_score": float(range_score),
        "breakout_score": float(breakout),
        "chop_score": float(chop),
        "regime_confidence": float(confidence),
        "regime_dwell_bars": float(dwell_bars),
        "regime_flip_count_1h": float(flip_count_1h),
    }


def directional_efficiency_label(forward_5m: Sequence[Kline]) -> float | None:
    """Forward directional efficiency in [0, 1] over the next 5m bars (research label only).

    1.0 = a perfectly clean directional move, 0.0 = pure chop. ``None`` when there aren't enough
    forward bars to measure. This is a *future* outcome, used only for offline training - never at
    inference.
    """
    window = list(forward_5m)[:DIRECTIONAL_EFFICIENCY_HORIZON_5M]
    if len(window) < 3:
        return None
    # efficiency_ratio needs len(closes) > period; period = len-1 measures the whole window.
    return _clip01(feat.efficiency_ratio(window, len(window) - 1))


def bounded_adjustment(predicted_efficiency: float) -> float:
    """Map a predicted directional efficiency in [0, 1] to a confidence nudge in [-0.10, +0.10].

    0.5 (no directional information) -> 0.0; 1.0 -> +0.10; 0.0 -> -0.10. Always clamped to ±0.10.
    """
    raw = (_clip01(predicted_efficiency) - 0.5) * (2.0 * MAX_CONFIDENCE_ADJUSTMENT)
    return max(-MAX_CONFIDENCE_ADJUSTMENT, min(MAX_CONFIDENCE_ADJUSTMENT, raw))


@dataclass
class RegimeConfidenceModel:
    """Offline-trained model: predicts forward directional efficiency, mapped to a ±0.10 nudge."""

    regressor: HistGradientBoostingRegressor
    features: tuple[str, ...]
    n_train: int

    @classmethod
    def train(
        cls,
        rows: Sequence[Mapping[str, object]],
        *,
        features: tuple[str, ...] = REGIME_CONFIDENCE_FEATURES,
    ) -> RegimeConfidenceModel:
        """Train on rows carrying the overlay features + a ``directional_efficiency`` label."""
        labelled = [r for r in rows if _num(r.get("directional_efficiency")) is not None]
        if len(labelled) < 2:
            raise ValueError("need at least 2 labelled rows to train the regime confidence model")
        x = _matrix(labelled, features)
        y = np.array([float(_num(r.get("directional_efficiency")) or 0.0) for r in labelled])
        reg = HistGradientBoostingRegressor(**_HGB_KW).fit(x, y)
        return cls(regressor=reg, features=tuple(features), n_train=len(labelled))

    def predict_adjustment(self, feature_map: Mapping[str, object]) -> float:
        """Predict the bounded ±0.10 confidence adjustment for one feature mapping."""
        x = _matrix([feature_map], self.features)
        return bounded_adjustment(float(self.regressor.predict(x)[0]))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pickle.dumps(self))

    @classmethod
    def load(cls, path: Path) -> RegimeConfidenceModel:
        obj = pickle.loads(path.read_bytes())  # our own artifact, never untrusted input
        if not isinstance(obj, cls):
            raise TypeError("artifact is not a RegimeConfidenceModel")
        return obj


class RegimeConfidenceScorer:
    """Adapter the router calls: feature map -> bounded ±0.10 adjustment. Advisory only.

    The bound is enforced here as a final guard, so even a mis-trained model can never move
    confidence by more than ±0.10 (§10).
    """

    def __init__(self, model: RegimeConfidenceModel) -> None:
        self.model = model

    def adjustment(self, feature_map: Mapping[str, object]) -> float:
        adj = self.model.predict_adjustment(feature_map)
        return max(-MAX_CONFIDENCE_ADJUSTMENT, min(MAX_CONFIDENCE_ADJUSTMENT, adj))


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


def _clip01(value: float) -> float:
    return max(0.0, min(1.0, value))
