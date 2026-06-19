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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product
from typing import Any

from crypto_trading_bot.strategies.combination import RegimeRoutedStrategy, StrategyMember
from crypto_trading_bot.strategies.factory import build_strategy
from crypto_trading_bot.strategies.regime_gating import FAMILY_GATE

# Family order is fixed so suite names/ids are deterministic.
FAMILY_ORDER = ("trend", "range", "breakout")

# Regime gate + priority per family — single source of truth (shared with standalone gating).
_FAMILY_GATE = FAMILY_GATE


@dataclass(frozen=True)
class StrategyVariant:
    """A named parameter set for one family's strategy (a proposal to test)."""

    name: str  # globally unique, e.g. "trend_high_rr"
    family: str
    strategy_name: str  # a registered base strategy
    config: Mapping[str, str] = field(default_factory=dict)
    rationale: str = ""
    enabled: bool = True  # disabled variants are excluded from the suite product

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "family": self.family,
            "strategy_name": self.strategy_name,
            "config": dict(self.config),
            "rationale": self.rationale,
            "enabled": self.enabled,
        }


# Curated proposals per family — a baseline plus higher-RR / more-selective / structural
# variants. The list can grow freely: the suite product never explodes because variants are
# screened individually and only the top-K per family combine (see `select_viable_variants`).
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
        StrategyVariant(
            "trend_fast",
            "trend",
            "regime_trend_continuation",
            {"swing_lookback": "10"},
            "shorter swing window — react faster to pullbacks",
        ),
        StrategyVariant(
            "ma_trend",
            "trend",
            "ma_trend_pullback",
            {"reward_rr": "2.5"},
            "the moving-average pullback baseline, gated to trend regimes",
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
        StrategyVariant(
            "range_selective",
            "range",
            "range_mean_reversion_vwap",
            {"min_expected_move_pct": "0.005", "cost_buffer_mult": "3.0"},
            "fewer, higher-conviction mean-reversion entries",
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
        StrategyVariant(
            "breakout_wide",
            "breakout",
            "vol_expansion_breakout",
            {"breakout_window": "30"},
            "wider consolidation box before the break",
        ),
        StrategyVariant(
            "breakout_selective",
            "breakout",
            "vol_expansion_breakout",
            {"min_expected_move_pct": "0.005", "cost_buffer_mult": "3.0"},
            "fewer, higher-conviction breakouts",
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


def enumerate_suites(
    only: Mapping[str, list[str]] | None = None, *, max_per_family: int | None = None
) -> list[Suite]:
    """Cartesian product of the variants across families (deterministic order).

    Growth is bounded three ways so adding variants never explodes the product:

    * disabled variants (``enabled=False``) are excluded;
    * ``only`` (family → allowed variant names) restricts to a screened/viable subset — the
      anti-exponential lever; pass the output of :func:`select_viable_variants`;
    * ``max_per_family`` is a hard ceiling on variants per family (the first N enabled), so the
      product is at most ``max_per_family ** len(FAMILY_ORDER)`` regardless of catalog size.
    """
    per_family: list[list[StrategyVariant]] = []
    for family in FAMILY_ORDER:
        variants = [v for v in FAMILY_VARIANTS[family] if v.enabled]
        if only is not None and family in only:
            allowed = set(only[family])
            variants = [v for v in variants if v.name in allowed]
        if max_per_family is not None:
            variants = variants[:max_per_family]
        per_family.append(variants)
    combos = product(*per_family)
    return [Suite({v.family: v.name for v in combo}) for combo in combos]


@dataclass(frozen=True)
class VariantScreenResult:
    """An individual variant's screen score (from a single-strategy combined OOS backtest)."""

    variant: str
    family: str
    oos_net_profit: Decimal
    oos_passed: bool
    trade_count: int


def select_viable_variants(
    results: Sequence[VariantScreenResult], *, per_family: int = 2, min_trades: int = 1
) -> dict[str, list[str]]:
    """Keep only the **top ``per_family``** variants per family — the anti-exponential filter.

    Screen each variant on its own (linear in the catalog), then this keeps, per family, the
    best ``per_family`` by out-of-sample net profit (only those with at least ``min_trades``
    out-of-sample trades). The cross-family suite product is then over this small viable set, so
    a family with 10 variants still contributes only ``per_family`` to the product. Pass the
    result as ``only=`` to :func:`enumerate_suites`.
    """
    by_family: dict[str, list[VariantScreenResult]] = {}
    for r in results:
        if r.trade_count >= min_trades:
            by_family.setdefault(r.family, []).append(r)
    viable: dict[str, list[str]] = {}
    for family, rows in by_family.items():
        ranked = sorted(rows, key=lambda r: r.oos_net_profit, reverse=True)
        viable[family] = [r.variant for r in ranked[: max(1, per_family)]]
    return viable


def build_suite_from_config(
    config: Mapping[str, Any], *, detector: str = "base"
) -> RegimeRoutedStrategy:
    """Build the suite's regime-routed strategy from a ``{family: variant_name}`` config.

    ``detector`` selects the regime-detector approach used to route the members.
    """
    from crypto_trading_bot.strategies.regime_gating import build_detector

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
    return RegimeRoutedStrategy(
        chosen, detector=build_detector(detector), name="__".join(name_parts) or "suite"
    )
