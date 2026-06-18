"""Stable regime layer — hysteresis + a first-class volatility axis, driven by the measurement.

`scripts/run_regime_eval.py` showed two things about the base :class:`RegimeDetector` on real
data: (1) it **jitters** — a 23.5% bar-to-bar flip rate, with the range/vol labels flipping
every 1-2 bars; and (2) its **directional** labels carry no exploitable edge while its
**volatility** classification *is* forward-predictive. This layer acts on both findings without
rewriting (or weakening) the base detector:

* :class:`StableRegimeDetector` wraps the base and applies **confirmation hysteresis**: a new
  regime is only adopted after it has been seen ``confirm_bars`` times in a row, so transient
  one-bar flips are ignored and the label is stable. It is **stateful** — use one per stream.
* it also exposes a first-class :class:`VolatilityState` (compression / normal / expansion /
  high) — the axis the measurement found informative — for sizing / gating, independent of the
  (weak) directional label.

``classify`` returns a snapshot whose ``.regime`` is the *stable* label, so it is a drop-in for
the base detector (e.g. in the evaluation harness, where it should drop the flip rate sharply).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeConfig, RegimeDetector


class VolatilityState(StrEnum):
    compression = "compression"
    normal = "normal"
    expansion = "expansion"
    high = "high"


def classify_volatility_state(
    features: dict[str, float | None], config: RegimeConfig
) -> VolatilityState:
    """Map regime features to the (forward-predictive) volatility axis. Pure."""
    realized_vol = features.get("realized_vol") or 0.0
    atr_pct = features.get("atr_pct") or 0.0
    range_ratio = features.get("range_ratio")
    range_ratio = 1.0 if range_ratio is None else range_ratio
    if realized_vol >= config.high_vol_threshold:
        return VolatilityState.high
    if range_ratio >= config.expansion_ratio:
        return VolatilityState.expansion
    if atr_pct <= config.compression_atr_pct or range_ratio <= config.compression_ratio:
        return VolatilityState.compression
    return VolatilityState.normal


@dataclass(frozen=True)
class StableRegimeSnapshot:
    symbol: str
    timeframe: str
    timestamp: datetime | None
    regime: MarketRegime  # the STABLE (confirmed) regime — drop-in for RegimeSnapshot.regime
    raw_regime: MarketRegime  # what the base detector said this bar (pre-hysteresis)
    is_tradeable: bool
    volatility_state: VolatilityState
    confirm_count: int  # consecutive bars the pending candidate has been seen (0 if none)
    reason_codes: list[str] = field(default_factory=list)
    features: dict[str, float | None] = field(default_factory=dict)

    @property
    def is_transitioning(self) -> bool:
        return self.confirm_count > 0 and self.raw_regime != self.regime

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "regime": str(self.regime),
            "raw_regime": str(self.raw_regime),
            "is_tradeable": self.is_tradeable,
            "volatility_state": str(self.volatility_state),
            "confirm_count": self.confirm_count,
            "is_transitioning": self.is_transitioning,
            "reason_codes": list(self.reason_codes),
        }


class StableRegimeDetector:
    """Confirmation-hysteresis wrapper over :class:`RegimeDetector`. Stateful: one per stream."""

    def __init__(self, base: RegimeDetector | None = None, *, confirm_bars: int = 3) -> None:
        if confirm_bars < 1:
            raise ValueError("confirm_bars must be >= 1")
        self.base = base or RegimeDetector()
        self.confirm_bars = confirm_bars
        self._current: MarketRegime | None = None
        self._candidate: MarketRegime | None = None
        self._candidate_count = 0

    @property
    def config(self) -> RegimeConfig:
        return self.base.config

    def reset(self) -> None:
        self._current = None
        self._candidate = None
        self._candidate_count = 0

    def classify(
        self,
        history: Sequence[Kline],
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
    ) -> StableRegimeSnapshot:
        raw_snap = self.base.classify(history, symbol=symbol, timeframe=timeframe)
        raw = raw_snap.regime

        if self._current is None:
            # Adopt the first classification immediately (warmup seed).
            self._current = raw
            self._candidate = None
            self._candidate_count = 0
        elif raw == self._current:
            self._candidate = None
            self._candidate_count = 0
        else:
            if raw == self._candidate:
                self._candidate_count += 1
            else:
                self._candidate = raw
                self._candidate_count = 1
            if self._candidate_count >= self.confirm_bars:
                self._current = raw
                self._candidate = None
                self._candidate_count = 0

        stable = self._current
        vol_state = classify_volatility_state(raw_snap.features, self.base.config)
        reasons = [f"stable_regime={stable.value}", f"raw_regime={raw.value}"]
        if self._candidate_count > 0:
            reasons.append(
                f"pending={self._candidate.value if self._candidate else ''}"
                f" {self._candidate_count}/{self.confirm_bars}"
            )
        return StableRegimeSnapshot(
            symbol=raw_snap.symbol,
            timeframe=raw_snap.timeframe,
            timestamp=raw_snap.timestamp,
            regime=stable,
            raw_regime=raw,
            is_tradeable=stable.is_tradeable,
            volatility_state=vol_state,
            confirm_count=self._candidate_count,
            reason_codes=reasons,
            features=raw_snap.features,
        )
