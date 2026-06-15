"""Offline model evaluation (Phase 16).

Classification quality + **trade-economics** quality, reported per split (train /
validation / test) and broken down by strategy / regime / side on the test set. No
claim of edge is made here — a positive cost-adjusted out-of-sample expectancy for the
*accepted* group is the bar, and it is reported honestly (often it will not clear).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from crypto_trading_bot.ml.dataset import LabeledCandidate, candidate_features
from crypto_trading_bot.ml.model import TradeQualityModel
from crypto_trading_bot.ml.split import DatasetSplit


def _roc_auc(scores: Sequence[float], labels: Sequence[int]) -> float | None:
    pos = [s for s, y in zip(scores, labels, strict=True) if y == 1]
    neg = [s for s, y in zip(scores, labels, strict=True) if y == 0]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for q in neg:
            wins += 1.0 if p > q else (0.5 if p == q else 0.0)
    return wins / (len(pos) * len(neg))


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


@dataclass(frozen=True)
class SplitMetrics:
    n: int
    positives: int
    negatives: int
    threshold: float
    accuracy: float | None
    precision: float | None
    recall: float | None
    false_positive_rate: float | None
    false_negative_rate: float | None
    roc_auc: float | None
    confusion: dict[str, int]
    accepted: int
    rejected: int
    avg_future_r_accepted: float | None
    avg_future_r_rejected: float | None
    expectancy_r_accepted: float | None
    net_expectancy_r: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "positives": self.positives,
            "negatives": self.negatives,
            "threshold": self.threshold,
            "accuracy": self.accuracy,
            "precision": self.precision,
            "recall": self.recall,
            "false_positive_rate": self.false_positive_rate,
            "false_negative_rate": self.false_negative_rate,
            "roc_auc": self.roc_auc,
            "confusion": self.confusion,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "avg_future_r_accepted": self.avg_future_r_accepted,
            "avg_future_r_rejected": self.avg_future_r_rejected,
            "expectancy_r_accepted": self.expectancy_r_accepted,
            "net_expectancy_r": self.net_expectancy_r,
        }


def evaluate_split(
    model: TradeQualityModel, candidates: Sequence[LabeledCandidate], *, threshold: float = 0.5
) -> SplitMetrics:
    """Classification + trade-economics metrics for one split at a decision threshold."""
    n = len(candidates)
    labels = [c.label for c in candidates]
    scores = [model.predict_proba(candidate_features(c)) for c in candidates]
    preds = [1 if s >= threshold else 0 for s in scores]
    future_r = [c.future_r for c in candidates]

    tp = sum(1 for p, y in zip(preds, labels, strict=True) if p == 1 and y == 1)
    fp = sum(1 for p, y in zip(preds, labels, strict=True) if p == 1 and y == 0)
    tn = sum(1 for p, y in zip(preds, labels, strict=True) if p == 0 and y == 0)
    fn = sum(1 for p, y in zip(preds, labels, strict=True) if p == 0 and y == 1)

    accepted_r = [r for p, r in zip(preds, future_r, strict=True) if p == 1 and r is not None]
    rejected_r = [r for p, r in zip(preds, future_r, strict=True) if p == 0 and r is not None]
    all_r = [r for r in future_r if r is not None]

    return SplitMetrics(
        n=n,
        positives=sum(labels),
        negatives=n - sum(labels),
        threshold=threshold,
        accuracy=((tp + tn) / n) if n else None,
        precision=(tp / (tp + fp)) if (tp + fp) else None,
        recall=(tp / (tp + fn)) if (tp + fn) else None,
        false_positive_rate=(fp / (fp + tn)) if (fp + tn) else None,
        false_negative_rate=(fn / (fn + tp)) if (fn + tp) else None,
        roc_auc=_roc_auc(scores, labels),
        confusion={"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        accepted=sum(preds),
        rejected=n - sum(preds),
        avg_future_r_accepted=_mean(accepted_r),
        avg_future_r_rejected=_mean(rejected_r),
        expectancy_r_accepted=_mean(accepted_r),  # mean realized R of accepted trades
        net_expectancy_r=_mean(all_r),  # mean realized R if all candidates were taken
    )


def _breakdown(
    model: TradeQualityModel,
    candidates: Sequence[LabeledCandidate],
    key: Callable[[LabeledCandidate], str],
    *,
    threshold: float,
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[LabeledCandidate]] = {}
    for c in candidates:
        groups.setdefault(key(c), []).append(c)
    return {
        name: evaluate_split(model, rows, threshold=threshold).to_dict()
        for name, rows in sorted(groups.items())
    }


@dataclass(frozen=True)
class EvaluationReport:
    model: dict[str, object]
    threshold: float
    split_sizes: dict[str, int]
    split_periods: dict[str, dict[str, str | None]]
    train: dict[str, Any]
    validation: dict[str, Any]
    test: dict[str, Any]
    test_by_strategy: dict[str, dict[str, Any]]
    test_by_regime: dict[str, dict[str, Any]]
    test_by_side: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "threshold": self.threshold,
            "split_sizes": self.split_sizes,
            "split_periods": self.split_periods,
            "train": self.train,
            "validation": self.validation,
            "test": self.test,
            "test_by_strategy": self.test_by_strategy,
            "test_by_regime": self.test_by_regime,
            "test_by_side": self.test_by_side,
        }


def evaluate_model(
    model: TradeQualityModel, split: DatasetSplit, *, threshold: float = 0.5
) -> EvaluationReport:
    """Full report: per-split metrics + test-set breakdowns. Test is never tuned on."""
    return EvaluationReport(
        model=model.metadata().to_dict(),
        threshold=threshold,
        split_sizes=split.sizes(),
        split_periods=split.periods(),
        train=evaluate_split(model, split.train, threshold=threshold).to_dict(),
        validation=evaluate_split(model, split.validation, threshold=threshold).to_dict(),
        test=evaluate_split(model, split.test, threshold=threshold).to_dict(),
        test_by_strategy=_breakdown(
            model, split.test, lambda c: c.strategy_name, threshold=threshold
        ),
        test_by_regime=_breakdown(
            model, split.test, lambda c: c.regime or "unknown", threshold=threshold
        ),
        test_by_side=_breakdown(model, split.test, lambda c: c.side, threshold=threshold),
    )
