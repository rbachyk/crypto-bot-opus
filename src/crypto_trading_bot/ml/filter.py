"""MLTradeQualityFilter v1 (Phase 16).

A **filter**, not a strategy. After a rule-based strategy produces a candidate, the
filter scores it and returns approve/reject. It:

* never creates trades (it returns a :class:`FilterDecision`, not a ``Signal``/order),
* never sizes positions, moves stops, or touches risk limits / emergency stop,
* never contacts an exchange,
* never trains or self-modifies at decision time (``evaluate`` only calls
  ``predict_proba``; there is no online-learning path).

The flow is: strategy router → strategy candidate → **ML filter (this)** → risk engine
(final authority) → execution. Even an ML-approved candidate must still pass every
deterministic risk check. **Safe fallback:** if no model is available the filter
**rejects** (`model_unavailable`) unless an explicit research bypass is configured for a
research mode — it never silently approves on failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from crypto_trading_bot.ml.dataset import FEATURE_SET_VERSION
from crypto_trading_bot.ml.model import TradeQualityModel


@dataclass(frozen=True)
class FilterDecision:
    approved: bool
    score: float | None
    threshold: float
    model_name: str | None
    model_version: str | None
    feature_set_version: str | None
    reason_codes: tuple[str, ...]
    fallback_used: bool
    bot_instance_id: str
    features: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "score": self.score,
            "threshold": self.threshold,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "feature_set_version": self.feature_set_version,
            "reason_codes": list(self.reason_codes),
            "fallback_used": self.fallback_used,
            "bot_instance_id": self.bot_instance_id,
            "features": dict(self.features),
        }


class MLTradeQualityFilter:
    def __init__(
        self,
        model: TradeQualityModel | None,
        *,
        threshold: float = 0.5,
        required: bool = True,
        allow_research_bypass: bool = False,
        feature_set_version: str = FEATURE_SET_VERSION,
        bot_instance_id: str = "opus",
    ) -> None:
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold must be in [0, 1]")
        self.model = model
        self.threshold = threshold
        self.required = required
        self.allow_research_bypass = allow_research_bypass
        self.feature_set_version = feature_set_version
        self.bot_instance_id = bot_instance_id

    def evaluate(
        self, features: dict[str, float], *, research_mode: bool = False
    ) -> FilterDecision:
        """Approve/reject a candidate from its decision-time features (no side effects)."""
        if self.model is None:
            # Never silently approve on failure. Bypass only if explicitly configured
            # for a research mode; otherwise reject.
            if self.allow_research_bypass and research_mode and not self.required:
                return self._decision(
                    approved=True,
                    score=None,
                    reasons=("model_unavailable", "research_bypass"),
                    fallback_used=True,
                    features=features,
                    model_name=None,
                    model_version=None,
                )
            return self._decision(
                approved=False,
                score=None,
                reasons=("model_unavailable",),
                fallback_used=True,
                features=features,
                model_name=None,
                model_version=None,
            )

        meta = self.model.metadata()
        score = self.model.predict_proba(features)
        approved = score >= self.threshold
        reasons = ("approved_by_model",) if approved else ("score_below_threshold",)
        return self._decision(
            approved=approved,
            score=score,
            reasons=reasons,
            fallback_used=False,
            features=features,
            model_name=meta.name,
            model_version=meta.version,
        )

    def _decision(
        self,
        *,
        approved: bool,
        score: float | None,
        reasons: tuple[str, ...],
        fallback_used: bool,
        features: dict[str, float],
        model_name: str | None,
        model_version: str | None,
    ) -> FilterDecision:
        return FilterDecision(
            approved=approved,
            score=score,
            threshold=self.threshold,
            model_name=model_name,
            model_version=model_version,
            feature_set_version=self.feature_set_version,
            reason_codes=reasons,
            fallback_used=fallback_used,
            bot_instance_id=self.bot_instance_id,
            features=dict(features),
        )
