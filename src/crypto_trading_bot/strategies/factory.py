"""Build a strategy by name + JSON-ish config overrides — for experiment comparison.

The experiment store needs to instantiate any registered strategy from a stored spec
(``name`` + a dict of ``config`` overrides), so different **configs** and different
**families** can be compared on the same multi-symbol base. Overrides are coerced to each
parameter's declared type (Decimal / int / float / bool) so they can arrive as strings from
a form or JSON. Unknown strategy names and unknown override keys are rejected loudly.

``STRATEGY_FAMILIES`` groups the registered strategies into the trend / range / breakout
families the comparison iterates over.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import Any

from crypto_trading_bot.strategies.base import Strategy
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from crypto_trading_bot.strategies.mean_reversion import (
    RangeMeanReversionConfig,
    RangeMeanReversionVWAPStrategy,
)
from crypto_trading_bot.strategies.trend_continuation import (
    RegimeTrendContinuationStrategy,
    TrendContinuationConfig,
)
from crypto_trading_bot.strategies.volatility_breakout import (
    VolatilityBreakoutConfig,
    VolatilityExpansionBreakoutStrategy,
)

STRATEGY_FAMILIES: dict[str, str] = {
    "ma_trend_pullback": "trend",
    "regime_trend_continuation": "trend",
    "vol_expansion_breakout": "breakout",
    "range_mean_reversion_vwap": "range",
    # A cross-family combination: the regime router picks a member per regime.
    "regime_router_default": "combination",
}

# Config-dataclass strategies: name -> (strategy class, config class). The strategy class is
# typed ``Any`` because each takes its own config dataclass (not the base ``Strategy`` ctor).
_CONFIG_STRATEGIES: dict[str, tuple[Any, type]] = {
    "regime_trend_continuation": (RegimeTrendContinuationStrategy, TrendContinuationConfig),
    "vol_expansion_breakout": (VolatilityExpansionBreakoutStrategy, VolatilityBreakoutConfig),
    "range_mean_reversion_vwap": (RangeMeanReversionVWAPStrategy, RangeMeanReversionConfig),
}

# Baseline takes plain kwargs (no config dataclass); its defaults define the coercion types.
_MA_DEFAULTS: dict[str, Any] = {
    "fast_period": 10,
    "slow_period": 30,
    "stop_pct": Decimal("0.01"),
    "reward_rr": Decimal("2"),
    "allow_short": True,
}


def strategy_names() -> list[str]:
    return sorted(STRATEGY_FAMILIES)


def family_of(name: str) -> str:
    if name not in STRATEGY_FAMILIES:
        raise KeyError(f"unknown strategy: {name!r}")
    return STRATEGY_FAMILIES[name]


def _coerce(default_value: Any, raw: Any) -> Any:
    t = type(default_value)
    if t is bool:
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if t is Decimal:
        return Decimal(str(raw))
    if t is int:
        return int(raw)
    if t is float:
        return float(raw)
    return raw


def build_strategy(name: str, overrides: Mapping[str, Any] | None = None) -> Strategy:
    """Instantiate a registered strategy with ``overrides`` coerced to each param's type."""
    overrides = overrides or {}
    if name == "regime_router_default":
        if overrides:
            raise KeyError("regime_router_default takes no config overrides (composite strategy)")
        from crypto_trading_bot.strategies.combination import build_default_combination

        return build_default_combination()
    if name == "ma_trend_pullback":
        for key in overrides:
            if key not in _MA_DEFAULTS:
                raise KeyError(f"unknown override {key!r} for {name}")
        kwargs = {k: _coerce(_MA_DEFAULTS[k], v) for k, v in overrides.items()}
        return MovingAverageTrendPullback(**kwargs)

    if name not in _CONFIG_STRATEGIES:
        raise KeyError(f"unknown strategy: {name!r}")
    cls, cfg_cls = _CONFIG_STRATEGIES[name]
    default_cfg = cfg_cls()
    coerced: dict[str, Any] = {}
    for key, value in overrides.items():
        if not hasattr(default_cfg, key):
            raise KeyError(f"unknown override {key!r} for {name}")
        coerced[key] = _coerce(getattr(default_cfg, key), value)
    return cls(replace(default_cfg, **coerced))
