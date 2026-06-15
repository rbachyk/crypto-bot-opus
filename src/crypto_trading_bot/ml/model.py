"""Trade-quality models (Phase 16) — pure-Python, deterministic, offline-trained.

A model estimates the probability that a candidate trade reaches its target before its
stop (``predict_proba`` ∈ [0, 1]). Models are **offline** only: training happens in a
research script/notebook, never during paper/demo/live. There is deliberately **no**
``partial_fit`` / online-update path.

Two implementations, no heavy ML dependency:

* ``BaselineHeuristicModel`` — transparent, *untrained* fixed-weight scorer; the safe
  default and the fallback when no trained model is available.
* ``LogisticRegressionModel`` — a tiny deterministic gradient-descent logistic
  regression (standardized features), trained offline via :meth:`fit`.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from crypto_trading_bot.ml.dataset import FEATURE_NAMES, FEATURE_SET_VERSION, LABEL_DEF_VERSION


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


@dataclass(frozen=True)
class ModelMetadata:
    name: str
    version: str
    feature_set_version: str
    label_def_version: str
    trained: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "feature_set_version": self.feature_set_version,
            "label_def_version": self.label_def_version,
            "trained": self.trained,
        }


class TradeQualityModel(ABC):
    """Estimates P(candidate reaches target before stop). It NEVER creates trades."""

    name: str = "model"
    version: str = "0.1.0"

    @abstractmethod
    def predict_proba(self, features: dict[str, float]) -> float:
        """Probability in [0, 1] that the candidate is a win. Must be deterministic."""
        raise NotImplementedError

    @abstractmethod
    def metadata(self) -> ModelMetadata:
        raise NotImplementedError


class BaselineHeuristicModel(TradeQualityModel):
    """Untrained, transparent baseline: monotonic in planned RR & expected move, with a
    spread penalty. A deterministic reference / safe default — not a learned edge."""

    name = "baseline_heuristic"
    version = "0.1.0"

    def predict_proba(self, features: dict[str, float]) -> float:
        rr = features.get("planned_rr", 0.0)
        expected_move = features.get("expected_move_pct", 0.0)
        spread_bps = features.get("spread_bps", 0.0)
        z = -1.0 + 0.8 * rr + 40.0 * expected_move - 0.05 * spread_bps
        return _sigmoid(z)

    def metadata(self) -> ModelMetadata:
        return ModelMetadata(
            name=self.name,
            version=self.version,
            feature_set_version=FEATURE_SET_VERSION,
            label_def_version=LABEL_DEF_VERSION,
            trained=False,
        )


class LogisticRegressionModel(TradeQualityModel):
    """Deterministic, dependency-free logistic regression (offline ``fit`` only)."""

    name = "logistic_regression"
    version = "0.1.0"

    def __init__(self, feature_names: Sequence[str] = FEATURE_NAMES) -> None:
        self.feature_names = tuple(feature_names)
        self._weights: list[float] = [0.0] * len(self.feature_names)
        self._bias: float = 0.0
        self._mean: list[float] = [0.0] * len(self.feature_names)
        self._std: list[float] = [1.0] * len(self.feature_names)
        self._trained = False

    # -------------------------------------------------------------- offline
    def fit(
        self,
        rows: Sequence[dict[str, float]],
        labels: Sequence[int],
        *,
        epochs: int = 400,
        lr: float = 0.1,
        l2: float = 0.0,
    ) -> LogisticRegressionModel:
        """Train by deterministic full-batch gradient descent (no randomness)."""
        if len(rows) != len(labels):
            raise ValueError("rows and labels length mismatch")
        if not rows:
            raise ValueError("cannot train on an empty dataset")
        n_features = len(self.feature_names)
        x = [[float(r.get(name, 0.0)) for name in self.feature_names] for r in rows]

        # Standardize (store mean/std for inference). Constant columns -> std 1.
        for j in range(n_features):
            col = [row[j] for row in x]
            mean = sum(col) / len(col)
            var = sum((v - mean) ** 2 for v in col) / len(col)
            std = math.sqrt(var) if var > 1e-12 else 1.0
            self._mean[j], self._std[j] = mean, std
        xs = [[(row[j] - self._mean[j]) / self._std[j] for j in range(n_features)] for row in x]

        w = [0.0] * n_features
        b = 0.0
        n = len(xs)
        for _ in range(epochs):
            grad_w = [0.0] * n_features
            grad_b = 0.0
            for row, y in zip(xs, labels, strict=True):
                z = b + sum(w[j] * row[j] for j in range(n_features))
                err = _sigmoid(z) - float(y)
                grad_b += err
                for j in range(n_features):
                    grad_w[j] += err * row[j]
            b -= lr * (grad_b / n)
            for j in range(n_features):
                w[j] -= lr * (grad_w[j] / n + l2 * w[j])
        self._weights, self._bias, self._trained = w, b, True
        return self

    # ------------------------------------------------------------- predict
    @property
    def trained(self) -> bool:
        return self._trained

    def predict_proba(self, features: dict[str, float]) -> float:
        if not self._trained:
            raise RuntimeError("model is not trained; call fit() offline first")
        z = self._bias
        for j, name in enumerate(self.feature_names):
            std = self._std[j] or 1.0
            xj = (float(features.get(name, 0.0)) - self._mean[j]) / std
            z += self._weights[j] * xj
        return _sigmoid(z)

    def metadata(self) -> ModelMetadata:
        return ModelMetadata(
            name=self.name,
            version=self.version,
            feature_set_version=FEATURE_SET_VERSION,
            label_def_version=LABEL_DEF_VERSION,
            trained=self._trained,
        )
