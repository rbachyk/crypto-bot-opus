"""Two-leg delta-neutral basis carry — does the funding edge survive the spot leg?

Slice 1 (`analytics/funding_carry.py`) showed the *perp* leg's funding clears its own
costs. But a real carry holds **long spot + short perp**, and that adds a price component
the funding-only check ignores: the **basis** ``perp - spot``. A 1:1 unit hedge is
delta-neutral (the legs' price P&L cancels), so the residual price P&L over a hold is
exactly the *change in basis*:

    price_pnl = units · (basis_entry - basis_exit)

A short-perp/long-spot position therefore profits when basis **converges** (you sold the
perp premium and it decayed) and loses when basis **widens**. Funding and basis are linked:
positive funding is the mechanism that pulls a perp premium back toward spot, so collecting
funding usually coincides with a premium that should decay — but entry/exit timing adds
real risk. This module quantifies it.

Pure and deterministic (no I/O). It evaluates a static long-spot/short-perp hold over an
aligned series of (funding rate, perp price, spot price) settlements and reports the full
net yield = funding + basis convergence - setup - rebalancing, plus a **basis-stress** case
that forces the exit at the most adverse basis seen in the window.

This does not yet model margin/borrow financing or liquidation top-ups beyond a configurable
rebalancing drag (slice 4 concerns). A positive *stress* verdict here is the real green
light; a negative base verdict rules carry out.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.market_data import FundingRate, Kline
from crypto_trading_bot.serialization import decimal_str

_BPS = Decimal("10000")
_HOURS_PER_YEAR = Decimal(365 * 24)


@dataclass(frozen=True)
class BasisCarryConfig:
    """Costs for a two-leg delta-neutral carry (per fill, fraction of notional)."""

    taker_fee_bps: Decimal = Decimal("5.5")
    half_spread_bps: Decimal = Decimal("1")
    slippage_bps: Decimal = Decimal("2")
    legs: int = 2  # long spot + short perp
    # Ongoing re-hedge / margin-maintenance drag, modeled as an estimate (not delta
    # rebalancing — a 1:1 unit hedge needs none — but trims, margin moves, compounding).
    rebalances_per_year: int = 52  # weekly
    rebalance_fraction: Decimal = Decimal("0.05")  # fraction of notional re-traded each time
    fills_per_rebalance: int = 2

    @property
    def per_fill_rate(self) -> Decimal:
        return (self.taker_fee_bps + self.half_spread_bps + self.slippage_bps) / _BPS

    @property
    def setup_cost(self) -> Decimal:
        """One-time cost to open AND close both legs (2 fills per leg)."""
        return self.per_fill_rate * 2 * self.legs

    @property
    def rebalance_drag_annualized(self) -> Decimal:
        """Estimated annual cost of re-hedging/margin maintenance, fraction of notional."""
        return (
            Decimal(self.rebalances_per_year)
            * self.rebalance_fraction
            * self.per_fill_rate
            * Decimal(self.fills_per_rebalance)
        )


@dataclass(frozen=True)
class BasisCarryPoint:
    """One aligned settlement: funding rate plus executable perp/spot prices."""

    funding_time: datetime
    rate: Decimal
    perp_price: Decimal
    spot_price: Decimal
    interval_hours: int = 8

    @property
    def basis(self) -> Decimal:
        return self.perp_price - self.spot_price

    @property
    def basis_bps(self) -> Decimal:
        return (self.perp_price - self.spot_price) / self.spot_price * _BPS


@dataclass(frozen=True)
class BasisCarryReport:
    symbol: str
    start: str | None
    end: str | None
    n_settlements: int
    interval_hours: int
    years: Decimal
    # returns over the whole hold, as a fraction of entry notional
    funding_return: Decimal
    basis_return: Decimal
    setup_cost: Decimal
    rebalance_drag: Decimal
    total_net_return: Decimal
    total_net_annualized: Decimal
    funding_annualized: Decimal
    basis_annualized: Decimal
    rebalance_drag_annualized: Decimal
    # basis statistics (bps of spot)
    entry_basis_bps: Decimal
    exit_basis_bps: Decimal
    mean_basis_bps: Decimal
    basis_vol_bps: Decimal
    min_basis_bps: Decimal
    max_basis_bps: Decimal
    pct_basis_positive: Decimal
    # adverse-exit stress: forced to close at the worst (highest) basis in the window
    basis_return_stress: Decimal
    total_net_return_stress: Decimal
    total_net_annualized_stress: Decimal
    edge_survives_basis: bool  # base-case net annualized > 0
    edge_survives_basis_stress: bool  # worst-exit-basis net annualized > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "start": self.start,
            "end": self.end,
            "n_settlements": self.n_settlements,
            "interval_hours": self.interval_hours,
            "years": decimal_str(self.years),
            "edge_survives_basis": self.edge_survives_basis,
            "edge_survives_basis_stress": self.edge_survives_basis_stress,
            "returns": {
                "funding_return": decimal_str(self.funding_return),
                "basis_return": decimal_str(self.basis_return),
                "setup_cost": decimal_str(self.setup_cost),
                "rebalance_drag": decimal_str(self.rebalance_drag),
                "total_net_return": decimal_str(self.total_net_return),
            },
            "annualized": {
                "funding": decimal_str(self.funding_annualized),
                "basis": decimal_str(self.basis_annualized),
                "rebalance_drag": decimal_str(self.rebalance_drag_annualized),
                "total_net": decimal_str(self.total_net_annualized),
                "total_net_stress": decimal_str(self.total_net_annualized_stress),
            },
            "basis_bps": {
                "entry": decimal_str(self.entry_basis_bps),
                "exit": decimal_str(self.exit_basis_bps),
                "mean": decimal_str(self.mean_basis_bps),
                "vol": decimal_str(self.basis_vol_bps),
                "min": decimal_str(self.min_basis_bps),
                "max": decimal_str(self.max_basis_bps),
                "pct_positive": decimal_str(self.pct_basis_positive),
            },
            "stress": {
                "basis_return": decimal_str(self.basis_return_stress),
                "total_net_return": decimal_str(self.total_net_return_stress),
            },
        }


def build_basis_points(
    rates: Sequence[FundingRate],
    perp_klines: Sequence[Kline],
    spot_klines: Sequence[Kline],
) -> list[BasisCarryPoint]:
    """Align funding settlements with perp & spot closes at the settlement timestamp.

    A settlement is kept only when both a perp and a spot candle open exactly at the
    funding time (8h boundaries land on kline opens); others are skipped. Pure.
    """
    perp_by_time = {k.open_time: k.close for k in perp_klines}
    spot_by_time = {k.open_time: k.close for k in spot_klines}
    points: list[BasisCarryPoint] = []
    for r in sorted(rates, key=lambda x: x.funding_time):
        perp = perp_by_time.get(r.funding_time)
        spot = spot_by_time.get(r.funding_time)
        if perp is None or spot is None or spot <= 0:
            continue
        points.append(
            BasisCarryPoint(
                funding_time=r.funding_time,
                rate=r.rate,
                perp_price=perp,
                spot_price=spot,
                interval_hours=r.interval_hours,
            )
        )
    return points


def analyze_basis_carry(
    points: Sequence[BasisCarryPoint],
    *,
    symbol: str,
    config: BasisCarryConfig | None = None,
) -> BasisCarryReport:
    """Evaluate a static long-spot/short-perp hold over aligned settlements. Pure."""
    if len(points) < 2:
        raise ValueError("need at least 2 aligned basis points to analyze carry")
    cfg = config or BasisCarryConfig()
    ordered = sorted(points, key=lambda p: p.funding_time)
    n = len(ordered)
    interval = ordered[0].interval_hours

    span_hours = Decimal(
        str((ordered[-1].funding_time - ordered[0].funding_time).total_seconds() / 3600.0)
    ) + Decimal(interval)
    years = span_hours / _HOURS_PER_YEAR if span_hours > 0 else Decimal("0")

    entry, exit_ = ordered[0], ordered[-1]
    entry_perp = entry.perp_price

    # Funding income (fraction of entry notional, per-settlement; matches slice 1).
    funding_return = sum((p.rate for p in ordered), Decimal("0"))

    # Basis convergence P&L for short-perp/long-spot = (basis_entry - basis_exit)/entry_perp.
    basis_return = (entry.basis - exit_.basis) / entry_perp

    # Adverse-exit stress: forced close at the highest basis in the window (worst for us).
    worst_exit_basis = max(p.basis for p in ordered)
    basis_return_stress = (entry.basis - worst_exit_basis) / entry_perp

    setup = cfg.setup_cost
    drag_ann = cfg.rebalance_drag_annualized
    rebalance_drag = drag_ann * years

    total_net_return = funding_return + basis_return - setup - rebalance_drag
    total_net_return_stress = funding_return + basis_return_stress - setup - rebalance_drag

    def annualize(value: Decimal) -> Decimal:
        return value / years if years > 0 else Decimal("0")

    # Basis statistics (bps of spot).
    basis_bps = [p.basis_bps for p in ordered]
    mean_basis = sum(basis_bps, Decimal("0")) / Decimal(n)
    variance = sum(((b - mean_basis) ** 2 for b in basis_bps), Decimal("0")) / Decimal(n)
    basis_vol = variance.sqrt()
    pct_positive = Decimal(sum(1 for b in basis_bps if b > 0)) / Decimal(n)

    return BasisCarryReport(
        symbol=symbol,
        start=entry.funding_time.isoformat(),
        end=exit_.funding_time.isoformat(),
        n_settlements=n,
        interval_hours=interval,
        years=years,
        funding_return=funding_return,
        basis_return=basis_return,
        setup_cost=setup,
        rebalance_drag=rebalance_drag,
        total_net_return=total_net_return,
        total_net_annualized=annualize(total_net_return),
        funding_annualized=annualize(funding_return),
        basis_annualized=annualize(basis_return),
        rebalance_drag_annualized=drag_ann,
        entry_basis_bps=entry.basis_bps,
        exit_basis_bps=exit_.basis_bps,
        mean_basis_bps=mean_basis,
        basis_vol_bps=basis_vol,
        min_basis_bps=min(basis_bps),
        max_basis_bps=max(basis_bps),
        pct_basis_positive=pct_positive,
        basis_return_stress=basis_return_stress,
        total_net_return_stress=total_net_return_stress,
        total_net_annualized_stress=annualize(total_net_return_stress),
        edge_survives_basis=annualize(total_net_return) > 0,
        edge_survives_basis_stress=annualize(total_net_return_stress) > 0,
    )
