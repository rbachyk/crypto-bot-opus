"""Strategy variants per family + suites (cross-family combinations) to backtest.

A **variant** is a named parameter set for one family's strategy (e.g. a higher reward/risk or a
more selective trend strategy). A **suite** is one variant from each family wired into a
:class:`~crypto_trading_bot.strategies.combination.RegimeRoutedStrategy` — the regime detector
routes to the eligible member per bar. ``enumerate_suites()`` is the cartesian product of the
variants, so every combination can be backtested on the multi-symbol combined base (with the
out-of-sample gate) and compared.

The variants are deliberately grounded in what the measurement already showed: OHLCV direction
for a taker dies on the ~17 bps round-trip cost wall and on overtrading. So beyond a baseline,
each family gets a **higher reward/risk** variant (winners must clear costs) and/or a **more
selective** variant (fewer, higher-conviction trades). These are *proposals to test*, not claims
of edge — nothing is promoted to demo/live until it passes the gate.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy, StrategyMember
from crypto_trading_bot.strategies.factory import build_strategy

# Family order is fixed so suite names/ids are deterministic.
FAMILY_ORDER = ("trend", "range", "breakout")

# Regime gate + priority per family (mirrors the default registry / combination).
_FAMILY_GATE: dict[str, tuple[frozenset[str], int]] = {
    "trend": (frozenset({"trend_up", "trend_down"}), 20),
    "breakout": (frozenset({"volatility_expansion", "trend_up", "trend_down"}), 10),
    "range": (frozenset({"range"}), 5),
}


@dataclass(frozen=True)
class StrategyVariant:
    """A named parameter set for one family's strategy (a proposal to test)."""

    name: str  # globally unique, e.g. "trend_high_rr"
    family: str
    strategy_name: str  # a registered base strategy
    config: Mapping[str, str] = field(default_factory=dict)
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "family": self.family,
            "strategy_name": self.strategy_name,
            "config": dict(self.config),
            "rationale": self.rationale,
        }


# Curated proposals. Baseline + a higher-RR and/or more-selective variant per family.
FAMILY_VARIANTS: dict[str, list[StrategyVariant]] = {
    "trend": [
        StrategyVariant("trend_base", "trend", "regime_trend_continuation", {}, "defaults"),
        StrategyVariant(
            "trend_high_rr",
            "trend",
            "regime_trend_continuation",
            {"target_rr": "2.5"},
            "wider target so winners clear the cost wall",
        ),
        StrategyVariant(
            "trend_selective",
            "trend",
            "regime_trend_continuation",
            {"min_expected_move_pct": "0.005", "cost_buffer_mult": "3.0"},
            "fewer, higher-conviction entries (anti-overtrading)",
        ),
    ],
    "range": [
        StrategyVariant("range_base", "range", "range_mean_reversion_vwap", {}, "defaults"),
        StrategyVariant(
            "range_high_rr",
            "range",
            "range_mean_reversion_vwap",
            {"min_rr": "1.5"},
            "raise the reward/risk floor",
        ),
    ],
    "breakout": [
        StrategyVariant("breakout_base", "breakout", "vol_expansion_breakout", {}, "defaults"),
        StrategyVariant(
            "breakout_high_rr",
            "breakout",
            "vol_expansion_breakout",
            {"target_rr": "3.0"},
            "wider target so breakout winners clear costs",
        ),
    ],
}

_BY_NAME: dict[str, StrategyVariant] = {v.name: v for vs in FAMILY_VARIANTS.values() for v in vs}


def all_variants() -> list[StrategyVariant]:
    return [v for fam in FAMILY_ORDER for v in FAMILY_VARIANTS[fam]]


def variant(name: str) -> StrategyVariant:
    if name not in _BY_NAME:
        raise KeyError(f"unknown variant: {name!r}")
    return _BY_NAME[name]


def _member(v: StrategyVariant) -> StrategyMember:
    regimes, priority = _FAMILY_GATE[v.family]
    return StrategyMember(build_strategy(v.strategy_name, v.config), regimes, priority)


@dataclass(frozen=True)
class Suite:
    """One variant from each family → a regime-routed combination to backtest."""

    variant_by_family: dict[str, str]  # family -> variant name

    @property
    def name(self) -> str:
        return "__".join(self.variant_by_family[f] for f in FAMILY_ORDER)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "variants": dict(self.variant_by_family)}


def enumerate_suites() -> list[Suite]:
    """Cartesian product of the variants across families (deterministic order)."""
    combos = product(*(FAMILY_VARIANTS[f] for f in FAMILY_ORDER))
    return [Suite({v.family: v.name for v in combo}) for combo in combos]


def build_suite_from_config(config: Mapping[str, Any]) -> RegimeRoutedStrategy:
    """Build the suite's regime-routed strategy from a ``{family: variant_name}`` config."""
    chosen: list[StrategyMember] = []
    name_parts: list[str] = []
    for family in FAMILY_ORDER:
        vname = config.get(family)
        if vname is None:
            continue
        v = variant(str(vname))
        if v.family != family:
            raise ValueError(f"variant {vname!r} is family {v.family!r}, not {family!r}")
        chosen.append(_member(v))
        name_parts.append(str(vname))
    if not chosen:
        raise ValueError("a suite needs at least one family variant")
    return RegimeRoutedStrategy(chosen, name="__".join(name_parts) or "suite")
