"""Controlled, offline ML trade-quality filtering (Phase 16).

ML here is a **filter**, not a strategy: rule-based strategies generate candidates, and
an offline-trained model may only **approve or reject** them. ML never generates signals,
never bypasses the strategy router or the deterministic risk engine, never self-modifies
during trading, and no model is approved for demo/live by default.
"""

from __future__ import annotations

from crypto_trading_bot.ml.dataset import (
    FEATURE_NAMES,
    FEATURE_SET_VERSION,
    LABEL_DEF_VERSION,
    LabeledCandidate,
    build_candidates,
    candidate_features,
    dataset_hash,
    features_from_inputs,
    to_vector,
)
from crypto_trading_bot.ml.evaluation import (
    EvaluationReport,
    SplitMetrics,
    evaluate_model,
    evaluate_split,
)
from crypto_trading_bot.ml.filter import FilterDecision, MLTradeQualityFilter
from crypto_trading_bot.ml.model import (
    BaselineHeuristicModel,
    LogisticRegressionModel,
    ModelMetadata,
    TradeQualityModel,
)
from crypto_trading_bot.ml.registry import (
    ModelEntry,
    ModelRegistry,
    ModelStatus,
    default_model_registry,
    modes_for_model_status,
)
from crypto_trading_bot.ml.split import DatasetSplit, chronological_split

__all__ = [
    "FEATURE_NAMES",
    "FEATURE_SET_VERSION",
    "LABEL_DEF_VERSION",
    "BaselineHeuristicModel",
    "DatasetSplit",
    "EvaluationReport",
    "FilterDecision",
    "LabeledCandidate",
    "LogisticRegressionModel",
    "MLTradeQualityFilter",
    "ModelEntry",
    "ModelMetadata",
    "ModelRegistry",
    "ModelStatus",
    "SplitMetrics",
    "TradeQualityModel",
    "build_candidates",
    "candidate_features",
    "chronological_split",
    "dataset_hash",
    "default_model_registry",
    "evaluate_model",
    "evaluate_split",
    "features_from_inputs",
    "modes_for_model_status",
    "to_vector",
]
