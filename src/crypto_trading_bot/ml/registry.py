"""Model registry + versioning + mode policy (Phase 16).

Tracks model metadata and **where a model may be active**. Conservative by construction:
the default `candidate` / `challenger` statuses permit **no** trading mode beyond
backtest research, and demo/live require an explicit `approved_*` status. No model is
approved for demo/live in this phase; promotion is a manual, gated, offline decision.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.ml.model import BaselineHeuristicModel, TradeQualityModel


class ModelStatus(StrEnum):
    candidate = "candidate"
    challenger = "challenger"
    approved_for_shadow = "approved_for_shadow"
    approved_for_demo = "approved_for_demo"
    approved_for_mainnet = "approved_for_mainnet"
    rejected = "rejected"
    disabled = "disabled"


# Status -> trading modes in which the model's filter MAY be active. backtest is always
# research-only; candidate/challenger never reach paper/shadow/demo/live.
_MODEL_MODE_POLICY: dict[ModelStatus, frozenset[TradingMode]] = {
    ModelStatus.candidate: frozenset({TradingMode.backtest}),
    ModelStatus.challenger: frozenset({TradingMode.backtest}),
    ModelStatus.approved_for_shadow: frozenset(
        {TradingMode.backtest, TradingMode.paper, TradingMode.shadow}
    ),
    ModelStatus.approved_for_demo: frozenset(
        {TradingMode.backtest, TradingMode.paper, TradingMode.shadow, TradingMode.bybit_demo}
    ),
    ModelStatus.approved_for_mainnet: frozenset(
        {
            TradingMode.backtest,
            TradingMode.paper,
            TradingMode.shadow,
            TradingMode.bybit_demo,
            TradingMode.live_mainnet,
        }
    ),
    ModelStatus.rejected: frozenset(),
    ModelStatus.disabled: frozenset(),
}


def modes_for_model_status(status: ModelStatus) -> frozenset[TradingMode]:
    return _MODEL_MODE_POLICY[status]


@dataclass(frozen=True)
class ModelEntry:
    model: TradeQualityModel
    status: ModelStatus = ModelStatus.candidate
    dataset_version: str | None = None
    training_period: dict[str, str | None] | None = None
    validation_period: dict[str, str | None] | None = None
    test_period: dict[str, str | None] | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    notes: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def name(self) -> str:
        return self.model.metadata().name

    @property
    def version(self) -> str:
        return self.model.metadata().version

    def allowed_modes(self) -> frozenset[TradingMode]:
        return modes_for_model_status(self.status)

    def metadata(self) -> dict[str, Any]:
        meta = self.model.metadata()
        return {
            "name": meta.name,
            "version": meta.version,
            "feature_set_version": meta.feature_set_version,
            "label_def_version": meta.label_def_version,
            "trained": meta.trained,
            "status": self.status.value,
            "dataset_version": self.dataset_version,
            "training_period": self.training_period,
            "validation_period": self.validation_period,
            "test_period": self.test_period,
            "metrics": self.metrics,
            "allowed_trading_modes": sorted(m.value for m in self.allowed_modes()),
            "notes": self.notes,
            "created_at": self.created_at.isoformat(),
        }


class ModelRegistry:
    def __init__(self, entries: Iterable[ModelEntry] | None = None) -> None:
        self._entries: dict[str, ModelEntry] = {}
        for entry in entries or ():
            self.register(entry)

    def register(self, entry: ModelEntry) -> ModelEntry:
        key = f"{entry.name}:{entry.version}"
        if key in self._entries:
            raise ValueError(f"model already registered: {key}")
        self._entries[key] = entry
        return entry

    def get(self, name: str, version: str) -> ModelEntry | None:
        return self._entries.get(f"{name}:{version}")

    def all(self) -> list[ModelEntry]:
        return [self._entries[k] for k in sorted(self._entries)]

    def __len__(self) -> int:
        return len(self._entries)


def default_model_registry() -> ModelRegistry:
    """The default registry: an untrained baseline as a `candidate` (backtest only).

    No model is approved for demo/live. A trained `LogisticRegressionModel` is added by
    an offline research script after evaluation, never automatically.
    """
    return ModelRegistry(
        [
            ModelEntry(
                model=BaselineHeuristicModel(),
                status=ModelStatus.candidate,
                notes="Untrained transparent baseline — research only; not a learned edge.",
            )
        ]
    )
