"""Candidate-trade dataset builder + labels + features (Phase 16).

Builds a dataset of **candidate trades** (one row per rule-based candidate the
backtester actually took — not per candle) for offline, controlled training of the
trade-quality filter. It reuses the **conservative** Phase 4/10 backtester to realize
each candidate's outcome (next-bar fills, stop-first intrabar ambiguity, after-cost R),
and pairs that outcome with the strategy's **decision-time** feature snapshot.

No look-ahead in *features*: the feature snapshot is exactly what the strategy saw at the
decision bar. The *label* is the realized future outcome (that is the point of a label).
Ambiguous OHLC candles (stop and target both touched) are resolved stop-first by the
backtester, so an ambiguous candidate is never silently labeled a win.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.backtest.costs import ConservativeCostModel
from crypto_trading_bot.backtest.engine import BacktestEngine
from crypto_trading_bot.backtest.models import BacktestConfig
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.strategies.base import Strategy

# Versioned contracts (bump when the definitions change; recorded in model metadata).
FEATURE_SET_VERSION = "fs_v1"
LABEL_DEF_VERSION = "binary_reach_target_before_stop_v1"

# Canonical, ordered numeric feature vector. Missing snapshot keys are 0-filled
# (documented). Regime is one-hot over the tradeable regimes.
FEATURE_NAMES: tuple[str, ...] = (
    "side_long",
    "planned_rr",
    "atr",
    "realized_vol",
    "trend_strength",
    "stretch_atr",
    "expansion_tr_ratio",
    "pullback_depth_atr",
    "body_strength",
    "close_location",
    "volume_zscore",
    "spread_bps",
    "stop_pct",
    "expected_move_pct",
    "regime_trend_up",
    "regime_trend_down",
    "regime_range",
    "regime_volatility_expansion",
)


@dataclass(frozen=True)
class LabeledCandidate:
    """One candidate trade: decision-time inputs + realized (label) outcome."""

    entry_time: datetime
    symbol: str
    source_mode: str
    strategy_name: str
    strategy_version: str
    config_version: str
    side: str
    regime: str | None
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    planned_rr: Decimal
    fees: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    funding: Decimal
    features: dict[str, float | None] = field(default_factory=dict)
    exit_reason: str = ""
    future_r: float | None = None  # realized R after costs (regression label)
    net_pnl: Decimal = Decimal("0")
    ambiguous: bool = False
    label: int = 0  # 1 = reached target before stop (conservative); else 0
    bot_instance_id: str = "opus"

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_time": self.entry_time.isoformat(),
            "symbol": self.symbol,
            "source_mode": self.source_mode,
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "config_version": self.config_version,
            "side": self.side,
            "regime": self.regime,
            "entry_price": str(self.entry_price),
            "stop_loss": str(self.stop_loss),
            "take_profit": str(self.take_profit),
            "planned_rr": str(self.planned_rr),
            "fees": str(self.fees),
            "spread_cost": str(self.spread_cost),
            "slippage_cost": str(self.slippage_cost),
            "funding": str(self.funding),
            "features": dict(self.features),
            "exit_reason": self.exit_reason,
            "future_r": self.future_r,
            "net_pnl": str(self.net_pnl),
            "ambiguous": self.ambiguous,
            "label": self.label,
            "bot_instance_id": self.bot_instance_id,
        }


def features_from_inputs(
    *, side: str, planned_rr: float, regime: str | None, snapshot: Mapping[str, float | None]
) -> dict[str, float]:
    """Canonical numeric features from decision-time inputs (shared by builder + agent)."""
    snap = snapshot or {}

    def g(key: str) -> float:
        v = snap.get(key)
        return float(v) if isinstance(v, (int, float)) else 0.0

    pullback = g("pullback_depth_atr_long") or g("pullback_depth_atr_short")
    return {
        "side_long": 1.0 if side == "long" else 0.0,
        "planned_rr": float(planned_rr),
        "atr": g("atr"),
        "realized_vol": g("realized_vol"),
        "trend_strength": g("trend_strength"),
        "stretch_atr": g("stretch_atr"),
        "expansion_tr_ratio": g("expansion_tr_ratio"),
        "pullback_depth_atr": pullback,
        "body_strength": g("body_strength"),
        "close_location": g("close_location"),
        "volume_zscore": g("volume_zscore"),
        "spread_bps": g("spread_bps"),
        "stop_pct": g("stop_pct"),
        "expected_move_pct": g("expected_move_pct"),
        "regime_trend_up": 1.0 if regime == "trend_up" else 0.0,
        "regime_trend_down": 1.0 if regime == "trend_down" else 0.0,
        "regime_range": 1.0 if regime == "range" else 0.0,
        "regime_volatility_expansion": 1.0 if regime == "volatility_expansion" else 0.0,
    }


def candidate_features(candidate: LabeledCandidate) -> dict[str, float]:
    """Canonical numeric features for a candidate (only decision-time inputs)."""
    return features_from_inputs(
        side=candidate.side,
        planned_rr=float(candidate.planned_rr),
        regime=candidate.regime,
        snapshot=candidate.features or {},
    )


def to_vector(features: dict[str, float]) -> list[float]:
    """Order a feature dict into the canonical vector (0-fill for any missing key)."""
    return [float(features.get(name, 0.0)) for name in FEATURE_NAMES]


def build_candidates(
    strategy: Strategy,
    candles: Sequence[Kline],
    *,
    cost_model: ConservativeCostModel | None = None,
    config: BacktestConfig | None = None,
    regime_detector: RegimeDetector | None = None,
    source_mode: str = "backtest",
    bot_instance_id: str = "opus",
) -> list[LabeledCandidate]:
    """Build labeled candidates by realizing outcomes with the conservative backtester.

    Each backtester trade is one candidate; its decision-time feature snapshot is
    recovered by re-evaluating the (deterministic) strategy on the same prefix. Labels:
    ``1`` iff the candidate reached its target before its stop (a ``take_profit`` exit),
    which is conservative for ambiguous candles (those resolve to ``stop_loss``).
    """
    cost_model = cost_model or ConservativeCostModel()
    config = config or BacktestConfig()
    detector = regime_detector or RegimeDetector()

    result = BacktestEngine(
        strategy, cost_model=cost_model, config=config, regime_detector=detector
    ).run(candles)

    # Decision-time feature snapshots, keyed by the *entry* bar's open_time (next bar).
    features_by_entry: dict[datetime, dict[str, float | None]] = {}
    for i in range(len(candles) - 1):
        if (i + 1) < strategy.warmup:
            continue
        signal = strategy.evaluate(candles[: i + 1])
        if signal.is_entry:
            features_by_entry[candles[i + 1].open_time] = dict(signal.features)

    candidates: list[LabeledCandidate] = []
    for trade in result.trades:
        snap = features_by_entry.get(trade.entry_time, {})
        candidates.append(
            LabeledCandidate(
                entry_time=trade.entry_time,
                symbol=trade.symbol,
                source_mode=source_mode,
                strategy_name=trade.strategy_name,
                strategy_version=trade.strategy_version,
                config_version=trade.config_version,
                side=trade.side,
                regime=trade.regime,
                entry_price=trade.entry_price,
                stop_loss=trade.stop_loss,
                take_profit=trade.take_profit,
                planned_rr=trade.planned_rr,
                fees=trade.fees,
                spread_cost=trade.spread_cost,
                slippage_cost=trade.slippage_cost,
                funding=trade.funding,
                features=snap,
                exit_reason=trade.exit_reason.value,
                future_r=float(trade.r_multiple) if trade.r_multiple is not None else None,
                net_pnl=trade.net_pnl,
                ambiguous=trade.ambiguous,
                label=1 if trade.exit_reason.value == "take_profit" else 0,
                bot_instance_id=bot_instance_id,
            )
        )
    return candidates


def dataset_hash(candidates: Sequence[LabeledCandidate]) -> str:
    """Stable 16-hex hash identifying a dataset (for reproducibility / model metadata)."""
    blob = json.dumps(
        {
            "feature_set_version": FEATURE_SET_VERSION,
            "label_def_version": LABEL_DEF_VERSION,
            "rows": [
                [c.entry_time.isoformat(), c.strategy_name, c.config_version, c.side, c.label]
                for c in candidates
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
