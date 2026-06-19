"""Validation gates for funding carry — walk-forward + cost sensitivity.

A single full-window ``static_net_annualized > 0`` is weak evidence: it can be a one-period
artifact, or a thin edge that any honest cost bump erases. This module adds the two checks the
roadmap requires before promotion:

* **Walk-forward** (:func:`walk_forward_funding`): split the settlement series into consecutive
  out-of-sample folds and re-measure the net edge in each. A *robust* edge is positive in most
  folds, not just on the full average — this is what kills "it only worked in one quarter."
* **Cost sensitivity** (:func:`cost_sensitivity_funding`): re-measure net annualized as the cost
  assumptions (taker fee + half-spread + slippage) scale up. A robust edge survives meaningfully
  higher costs; the **break-even cost multiple** says how much head-room there is.

Pure/deterministic (no I/O). All money/rates are :class:`~decimal.Decimal`. Research evidence
only — passing here does **not** enable demo/live; promotion stays gate-controlled.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.funding_carry import (
    FundingCarryConfig,
    analyze_funding_carry,
)
from crypto_trading_bot.domain.market_data import FundingRate
from crypto_trading_bot.serialization import decimal_str

_ZERO = Decimal("0")


# --------------------------------------------------------------------- walk-forward
@dataclass(frozen=True)
class CarryFold:
    index: int
    start: str | None
    end: str | None
    n_settlements: int
    net_annualized: Decimal
    pct_positive: Decimal
    edge_positive: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "n_settlements": self.n_settlements,
            "net_annualized": decimal_str(self.net_annualized),
            "pct_positive": decimal_str(self.pct_positive),
            "edge_positive": self.edge_positive,
        }


@dataclass(frozen=True)
class WalkForwardCriteria:
    """Conservative thresholds for a *robust* (time-stable) funding edge."""

    min_folds: int = 4
    min_fraction_positive: Decimal = Decimal("0.70")  # ≥70% of OOS folds net-positive
    require_mean_positive: bool = True


@dataclass(frozen=True)
class WalkForwardCarryReport:
    symbol: str
    n_folds: int
    folds: list[CarryFold]
    folds_positive: int
    fraction_positive: Decimal
    mean_net_annualized: Decimal
    median_net_annualized: Decimal
    min_net_annualized: Decimal
    full_net_annualized: Decimal  # monolithic full-window verdict, for comparison
    robust: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "n_folds": self.n_folds,
            "folds_positive": self.folds_positive,
            "fraction_positive": decimal_str(self.fraction_positive),
            "mean_net_annualized": decimal_str(self.mean_net_annualized),
            "median_net_annualized": decimal_str(self.median_net_annualized),
            "min_net_annualized": decimal_str(self.min_net_annualized),
            "full_net_annualized": decimal_str(self.full_net_annualized),
            "robust": self.robust,
            "folds": [f.to_dict() for f in self.folds],
        }


def walk_forward_funding(
    rates: Sequence[FundingRate],
    *,
    config: FundingCarryConfig | None = None,
    n_folds: int = 8,
    criteria: WalkForwardCriteria | None = None,
) -> WalkForwardCarryReport:
    """Split the settlement series into ``n_folds`` consecutive OOS folds and re-measure each.

    Each fold gets the full setup cost amortized over *its* span (conservative — a real hold
    spans folds, so this over-charges short folds, never under-charges). Robust if a high
    fraction of folds are net-positive and the average is positive.
    """
    cfg = config or FundingCarryConfig()
    crit = criteria or WalkForwardCriteria()
    ordered = sorted(rates, key=lambda r: r.funding_time)
    n = len(ordered)
    if n_folds < 1:
        raise ValueError("n_folds must be >= 1")
    if n < 2 * n_folds:
        raise ValueError(f"need >= {2 * n_folds} settlements for {n_folds} folds, got {n}")

    size = n // n_folds
    folds: list[CarryFold] = []
    for i in range(n_folds):
        lo = i * size
        hi = n if i == n_folds - 1 else (i + 1) * size  # last fold absorbs the remainder
        segment = ordered[lo:hi]
        rep = analyze_funding_carry(segment, config=cfg)
        folds.append(
            CarryFold(
                index=i,
                start=rep.start,
                end=rep.end,
                n_settlements=rep.n_settlements,
                net_annualized=rep.static_net_annualized,
                pct_positive=rep.pct_positive,
                edge_positive=rep.edge_positive,
            )
        )

    nets = [f.net_annualized for f in folds]
    positive = sum(1 for f in folds if f.edge_positive)
    frac_pos = Decimal(positive) / Decimal(len(folds))
    mean_net = sum(nets, _ZERO) / Decimal(len(nets))
    median_net = sorted(nets)[len(nets) // 2]
    full = analyze_funding_carry(ordered, config=cfg).static_net_annualized

    robust = (
        len(folds) >= crit.min_folds
        and frac_pos >= crit.min_fraction_positive
        and (mean_net > _ZERO or not crit.require_mean_positive)
    )
    return WalkForwardCarryReport(
        symbol=ordered[0].symbol,
        n_folds=len(folds),
        folds=folds,
        folds_positive=positive,
        fraction_positive=frac_pos,
        mean_net_annualized=mean_net,
        median_net_annualized=median_net,
        min_net_annualized=min(nets),
        full_net_annualized=full,
        robust=robust,
    )


# ----------------------------------------------------------------- cost sensitivity
@dataclass(frozen=True)
class CostSensitivityPoint:
    cost_multiple: Decimal
    net_annualized: Decimal
    edge_positive: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "cost_multiple": decimal_str(self.cost_multiple),
            "net_annualized": decimal_str(self.net_annualized),
            "edge_positive": self.edge_positive,
        }


@dataclass(frozen=True)
class CostSensitivityReport:
    symbol: str
    points: list[CostSensitivityPoint]
    breakeven_multiple: Decimal | None  # cost x-factor at which net crosses 0 (None if never +)
    survives_multiple: Decimal  # the cost x-factor it must survive to be "robust"
    robust: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "breakeven_multiple": decimal_str(self.breakeven_multiple)
            if self.breakeven_multiple is not None
            else None,
            "survives_multiple": decimal_str(self.survives_multiple),
            "robust": self.robust,
            "points": [p.to_dict() for p in self.points],
        }


def cost_sensitivity_funding(
    rates: Sequence[FundingRate],
    *,
    base_config: FundingCarryConfig | None = None,
    multiples: Sequence[Decimal] = (Decimal("1"), Decimal("1.5"), Decimal("2"), Decimal("3")),
    survives_multiple: Decimal = Decimal("1.5"),
) -> CostSensitivityReport:
    """Re-measure net annualized as costs scale; robust if it survives ``survives_multiple``x.

    Funding gross is cost-independent; only the amortized setup cost scales, so the break-even
    multiple is closed-form: ``gross_annualized / amortized_setup_at_1x``.
    """
    base = base_config or FundingCarryConfig()
    points: list[CostSensitivityPoint] = []
    for m in multiples:
        scaled = FundingCarryConfig(
            taker_fee_bps=base.taker_fee_bps * m,
            half_spread_bps=base.half_spread_bps * m,
            slippage_bps=base.slippage_bps * m,
            legs=base.legs,
        )
        rep = analyze_funding_carry(rates, config=scaled)
        points.append(
            CostSensitivityPoint(
                cost_multiple=m,
                net_annualized=rep.static_net_annualized,
                edge_positive=rep.edge_positive,
            )
        )

    # Break-even multiple from the 1x report: gross is fixed, amortized setup scales linearly.
    base_rep = analyze_funding_carry(rates, config=base)
    amort_1x = base_rep.static_gross_annualized - base_rep.static_net_annualized  # = setup/years
    gross = base_rep.static_gross_annualized
    breakeven = (gross / amort_1x) if amort_1x > _ZERO and gross > _ZERO else None

    robust = breakeven is not None and breakeven >= survives_multiple
    return CostSensitivityReport(
        symbol=base_rep.symbol,
        points=points,
        breakeven_multiple=breakeven,
        survives_multiple=survives_multiple,
        robust=robust,
    )


# --------------------------------------------------------------------- combined gate
def validate_funding_carry(
    rates: Sequence[FundingRate],
    *,
    config: FundingCarryConfig | None = None,
    n_folds: int = 8,
) -> dict[str, Any]:
    """Run both gates and return a combined, honest verdict (research evidence only)."""
    wf = walk_forward_funding(rates, config=config, n_folds=n_folds)
    cs = cost_sensitivity_funding(rates, base_config=config)
    passed = wf.robust and cs.robust
    return {
        "symbol": wf.symbol,
        "passed": passed,
        "reasons": _verdict_reasons(wf, cs),
        "walk_forward": wf.to_dict(),
        "cost_sensitivity": cs.to_dict(),
    }


def _verdict_reasons(wf: WalkForwardCarryReport, cs: CostSensitivityReport) -> list[str]:
    reasons: list[str] = []
    if not wf.robust:
        reasons.append(
            f"walk-forward fragile: only {wf.folds_positive}/{wf.n_folds} folds net-positive"
        )
    if not cs.robust:
        be = "never" if cs.breakeven_multiple is None else f"{decimal_str(cs.breakeven_multiple)}x"
        reasons.append(f"cost-fragile: edge breaks even at {be} costs (< {cs.survives_multiple}x)")
    if not reasons:
        reasons.append("robust across time + to higher costs (funding-only; basis/financing next)")
    return reasons
