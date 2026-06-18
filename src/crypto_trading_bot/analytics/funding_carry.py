"""Funding-carry economics — does perpetual funding carry pay after costs?

A **delta-neutral** carry holds a short perp + long spot (or the reverse): the spot leg
cancels price direction, while the perp leg collects funding every settlement (a short
perp collects when funding is positive — longs pay shorts). This module evaluates whether
the *funding stream itself* is a net-positive edge after transaction costs — the "Gate A"
for carry, mirroring the directional Gate A: **prove the edge before building execution.**

Pure and deterministic (no I/O). Money/rates are :class:`~decimal.Decimal`. It models two
policies over a funding-rate series:

* **static short-perp** — open once, hold; collects ``Σ rate`` (loses when funding is
  negative). Realistic and cheap (one setup cost).
* **always-collect (ceiling)** — flip the perp each time funding changes sign to always be
  on the receiving side; collects ``Σ |rate|`` minus a flip cost per sign change. An upper
  bound, not a recommendation.

This does **not** yet model spot-perp basis drift or periodic rebalancing (slice 3) — so a
*positive* verdict here is necessary but not sufficient; a *negative* one rules carry out.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from typing import Any

from crypto_trading_bot.domain.market_data import FundingRate
from crypto_trading_bot.serialization import decimal_str

_BPS = Decimal("10000")
_HOURS_PER_YEAR = Decimal(365 * 24)


@dataclass(frozen=True)
class FundingCarryConfig:
    """Conservative cost assumptions for a delta-neutral carry (per fill, of notional)."""

    taker_fee_bps: Decimal = Decimal("5.5")
    half_spread_bps: Decimal = Decimal("1")
    slippage_bps: Decimal = Decimal("2")
    legs: int = 2  # delta-neutral = short perp + long spot

    @property
    def per_fill_rate(self) -> Decimal:
        return (self.taker_fee_bps + self.half_spread_bps + self.slippage_bps) / _BPS

    @property
    def setup_cost(self) -> Decimal:
        """One-time cost to open AND close both legs (2 fills per leg)."""
        return self.per_fill_rate * 2 * self.legs

    @property
    def flip_cost(self) -> Decimal:
        """Cost to flip the perp leg only (close + reopen = 2 fills)."""
        return self.per_fill_rate * 2


@dataclass(frozen=True)
class FundingCarryReport:
    symbol: str
    start: str | None
    end: str | None
    n_settlements: int
    interval_hours: int
    settlements_per_year: Decimal
    years: Decimal
    mean_rate: Decimal
    median_rate: Decimal
    pct_positive: Decimal
    setup_cost: Decimal
    flip_cost: Decimal
    # static short-perp policy
    static_cumulative: Decimal
    static_net_cumulative: Decimal
    static_gross_annualized: Decimal
    static_net_annualized: Decimal
    static_max_drawdown: Decimal
    # always-collect ceiling
    dynamic_cumulative: Decimal
    dynamic_flips: int
    dynamic_net_cumulative: Decimal
    dynamic_net_annualized: Decimal
    edge_positive: bool  # static net annualized yield > 0

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "symbol": self.symbol,
            "start": self.start,
            "end": self.end,
            "n_settlements": self.n_settlements,
            "interval_hours": self.interval_hours,
            "settlements_per_year": decimal_str(self.settlements_per_year),
            "years": decimal_str(self.years),
            "mean_rate": decimal_str(self.mean_rate),
            "median_rate": decimal_str(self.median_rate),
            "pct_positive": decimal_str(self.pct_positive),
            "setup_cost": decimal_str(self.setup_cost),
            "flip_cost": decimal_str(self.flip_cost),
            "edge_positive": self.edge_positive,
            "static": {
                "cumulative": decimal_str(self.static_cumulative),
                "net_cumulative": decimal_str(self.static_net_cumulative),
                "gross_annualized": decimal_str(self.static_gross_annualized),
                "net_annualized": decimal_str(self.static_net_annualized),
                "max_drawdown": decimal_str(self.static_max_drawdown),
            },
            "always_collect_ceiling": {
                "cumulative": decimal_str(self.dynamic_cumulative),
                "flips": self.dynamic_flips,
                "net_cumulative": decimal_str(self.dynamic_net_cumulative),
                "net_annualized": decimal_str(self.dynamic_net_annualized),
            },
        }
        return d


def analyze_funding_carry(
    rates: Sequence[FundingRate], *, config: FundingCarryConfig | None = None
) -> FundingCarryReport:
    """Evaluate funding-carry economics over a settlement series. Pure/deterministic."""
    if len(rates) < 2:
        raise ValueError("need at least 2 funding settlements to analyze carry")
    cfg = config or FundingCarryConfig()
    ordered = sorted(rates, key=lambda r: r.funding_time)
    vals = [r.rate for r in ordered]
    n = len(vals)
    interval = ordered[0].interval_hours

    span_hours = Decimal(
        str((ordered[-1].funding_time - ordered[0].funding_time).total_seconds() / 3600.0)
    ) + Decimal(interval)
    years = span_hours / _HOURS_PER_YEAR if span_hours > 0 else Decimal("0")
    settlements_per_year = _HOURS_PER_YEAR / Decimal(interval)

    mean_rate = sum(vals, Decimal("0")) / Decimal(n)
    median_rate = sorted(vals)[n // 2]
    pct_positive = Decimal(sum(1 for v in vals if v > 0)) / Decimal(n)

    # Static short-perp: collect +rate each settlement; cumulative funding curve.
    static_cum = sum(vals, Decimal("0"))
    static_net_cum = static_cum - cfg.setup_cost
    gross_ann = mean_rate * settlements_per_year
    amortized_setup = (cfg.setup_cost / years) if years > 0 else Decimal("0")
    static_net_ann = gross_ann - amortized_setup
    # Max drawdown of the cumulative short-perp funding curve (adverse funding runs).
    run = peak = mdd = Decimal("0")
    for v in vals:
        run += v
        peak = max(peak, run)
        mdd = max(mdd, peak - run)

    # Always-collect ceiling: take |rate| each settlement, pay flip_cost per sign change.
    dyn_cum = sum((abs(v) for v in vals), Decimal("0"))
    flips = sum(1 for a, b in pairwise(vals) if (a > 0 and b < 0) or (a < 0 and b > 0))
    dyn_net_cum = dyn_cum - cfg.setup_cost - Decimal(flips) * cfg.flip_cost
    mean_abs = sum((abs(v) for v in vals), Decimal("0")) / Decimal(n)
    dyn_flip_drag = (Decimal(flips) * cfg.flip_cost / years) if years > 0 else Decimal("0")
    dyn_net_ann = mean_abs * settlements_per_year - dyn_flip_drag - amortized_setup

    return FundingCarryReport(
        symbol=ordered[0].symbol,
        start=ordered[0].funding_time.isoformat(),
        end=ordered[-1].funding_time.isoformat(),
        n_settlements=n,
        interval_hours=interval,
        settlements_per_year=settlements_per_year,
        years=years,
        mean_rate=mean_rate,
        median_rate=median_rate,
        pct_positive=pct_positive,
        setup_cost=cfg.setup_cost,
        flip_cost=cfg.flip_cost,
        static_cumulative=static_cum,
        static_net_cumulative=static_net_cum,
        static_gross_annualized=gross_ann,
        static_net_annualized=static_net_ann,
        static_max_drawdown=mdd,
        dynamic_cumulative=dyn_cum,
        dynamic_flips=flips,
        dynamic_net_cumulative=dyn_net_cum,
        dynamic_net_annualized=dyn_net_ann,
        edge_positive=static_net_ann > 0,
    )
