"""Funding-carry strategy contract — proposes a delta-neutral carry, never executes.

The directional :class:`~crypto_trading_bot.strategies.base.Strategy` produces a single-leg
``long``/``short``/``flat`` signal with a stop and target. A funding carry does not fit that
shape: it is a **two-leg, delta-neutral** position (short perp + long spot for positive
funding) held to collect funding, with no price stop/target — its decision is *open / hold /
unwind* driven by the trailing funding edge and the current basis, and it is **stateful**
(the proposal depends on whether a position is already open).

So carry gets its own contract here. It is deterministic and does no I/O: given a
:class:`CarryState` snapshot it returns a :class:`CarryProposal` with reason codes and a
feature snapshot. It **reuses the validated research math** (``analyze_funding_carry``) to
measure the trailing edge, so the strategy and the Gate-A-style research agree by construction.

Like every strategy, ``enabled_for_live`` is **False** and only flips after the validation
gates pass (`docs/validation_gates.md`). This module proposes; the deterministic risk engine
approves; execution (a later slice) executes. Strategy never bypasses risk authority.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from crypto_trading_bot.analytics.funding_carry import FundingCarryConfig, analyze_funding_carry
from crypto_trading_bot.domain.market_data import FundingRate


class CarryAction(StrEnum):
    open_carry = "open_carry"  # enter the delta-neutral position
    hold = "hold"  # keep the open position
    unwind = "unwind"  # close the open position
    no_trade = "no_trade"  # stay flat / do not open


class CarryLeg(StrEnum):
    """Direction of the delta-neutral pair (named by the perp leg)."""

    short_perp_long_spot = "short_perp_long_spot"  # collects POSITIVE funding
    long_perp_short_spot = "long_perp_short_spot"  # collects NEGATIVE funding (needs borrow)


@dataclass(frozen=True)
class CarryStrategyConfig:
    """Inspectable thresholds for the carry decision (annualized fractions / bps)."""

    open_hurdle_annualized: Decimal = Decimal("0.05")  # require >=5%/yr trailing net to open
    close_hurdle_annualized: Decimal = Decimal("0.02")  # unwind if edge decays below 2%/yr
    max_basis_bps: Decimal = Decimal("50")  # block/unwind if |basis| exceeds this
    min_pct_positive: Decimal = Decimal("0.6")  # funding must pay the receiving side >=60%
    min_settlements: int = 30  # trailing window must be at least this many settlements
    allow_negative_funding_carry: bool = False  # reverse carry needs asset borrow; off by default

    def as_params(self) -> dict[str, str]:
        return {
            "open_hurdle_annualized": str(self.open_hurdle_annualized),
            "close_hurdle_annualized": str(self.close_hurdle_annualized),
            "max_basis_bps": str(self.max_basis_bps),
            "min_pct_positive": str(self.min_pct_positive),
            "min_settlements": str(self.min_settlements),
            "allow_negative_funding_carry": str(self.allow_negative_funding_carry),
        }


@dataclass(frozen=True)
class CarryState:
    """The carry strategy's deterministic input snapshot (no I/O).

    ``recent_funding`` is the trailing window of settlements (oldest→newest); ``basis_bps`` is
    the current perp-vs-spot basis in bps (``None`` if spot is unavailable); ``position_open``
    says whether a carry is already held (the decision is stateful).
    """

    recent_funding: Sequence[FundingRate]
    basis_bps: Decimal | None = None
    position_open: bool = False


@dataclass(frozen=True)
class CarryProposal:
    action: CarryAction
    leg: CarryLeg | None = None
    rationale: str = ""
    reason_codes: tuple[str, ...] = ()
    features: Mapping[str, float | None] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        return self.action == CarryAction.open_carry

    def to_dict(self) -> dict[str, object]:
        return {
            "action": str(self.action),
            "leg": str(self.leg) if self.leg else None,
            "rationale": self.rationale,
            "reason_codes": list(self.reason_codes),
            "features": dict(self.features),
        }


class FundingCarryStrategy:
    """Deterministic, rule-based funding-carry strategy. Proposes only; never executes."""

    name: str = "funding_carry"
    version: str = "0.1.0"
    enabled_for_live: bool = False  # only flips after the validation gates pass

    def __init__(
        self,
        config: CarryStrategyConfig | None = None,
        *,
        cost_model: FundingCarryConfig | None = None,
    ) -> None:
        self.config = config or CarryStrategyConfig()
        self.cost_model = cost_model or FundingCarryConfig()

    def params(self) -> dict[str, str]:
        return self.config.as_params()

    def config_hash(self) -> str:
        blob = json.dumps(
            {"name": self.name, "version": self.version, "params": self.params()},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def propose(self, state: CarryState) -> CarryProposal:
        """Open / hold / unwind / no-trade for the current snapshot. Pure & deterministic."""
        cfg = self.config
        n = len(state.recent_funding)

        # Not enough trailing data to measure an edge at all.
        if n < max(2, cfg.min_settlements):
            return self._no_or_unwind(
                state,
                code="insufficient_funding_history",
                rationale=f"only {n} trailing settlements (<{cfg.min_settlements})",
                features={"n_settlements": float(n)},
            )

        report = analyze_funding_carry(state.recent_funding, config=self.cost_model)
        # Use the *sustainable* gross annualized yield (mean_rate * settlements/yr) as the
        # trailing edge, NOT static_net_annualized: the latter amortizes the one-time setup
        # cost over the short measurement window, which understates a position that is *held*.
        # The one-time setup is covered by requiring the open hurdle to clear it over a real
        # holding period; ongoing per-settlement costs are negligible vs. the funding stream.
        edge = report.static_gross_annualized
        pct_pos = report.pct_positive
        mean_rate = report.mean_rate
        basis = state.basis_bps
        features: dict[str, float | None] = {
            "n_settlements": float(n),
            "funding_gross_annualized": float(edge),
            "pct_positive": float(pct_pos),
            "mean_rate": float(mean_rate),
            "basis_bps": float(basis) if basis is not None else None,
        }

        # Which side collects? Sign of the mean funding rate.
        negative_carry = mean_rate < 0
        if negative_carry and not cfg.allow_negative_funding_carry:
            return self._no_or_unwind(
                state,
                code="negative_funding_carry_disabled",
                rationale="trailing funding is negative; reverse carry disabled",
                features=features,
            )
        leg = CarryLeg.long_perp_short_spot if negative_carry else CarryLeg.short_perp_long_spot

        basis_too_wide = basis is not None and abs(basis) > cfg.max_basis_bps

        if state.position_open:
            # Maintain unless the edge decayed or the basis blew out.
            if abs(edge) < cfg.close_hurdle_annualized:
                return CarryProposal(
                    CarryAction.unwind,
                    leg=leg,
                    rationale=f"edge {edge} below close hurdle {cfg.close_hurdle_annualized}",
                    reason_codes=("edge_decayed_below_close_hurdle",),
                    features=features,
                )
            if basis_too_wide:
                return CarryProposal(
                    CarryAction.unwind,
                    leg=leg,
                    rationale=f"basis {basis} bps exceeds max {cfg.max_basis_bps}",
                    reason_codes=("basis_too_wide",),
                    features=features,
                )
            return CarryProposal(
                CarryAction.hold,
                leg=leg,
                rationale="carry edge intact",
                reason_codes=("hold_carry",),
                features=features,
            )

        # Flat: decide whether to open.
        blockers: list[str] = []
        if abs(edge) < cfg.open_hurdle_annualized:
            blockers.append("funding_edge_below_open_hurdle")
        if pct_pos < cfg.min_pct_positive and not negative_carry:
            blockers.append("funding_pct_positive_too_low")
        if basis_too_wide:
            blockers.append("basis_too_wide")
        if blockers:
            return CarryProposal(
                CarryAction.no_trade,
                rationale="; ".join(blockers),
                reason_codes=tuple(blockers),
                features=features,
            )
        return CarryProposal(
            CarryAction.open_carry,
            leg=leg,
            rationale=f"trailing net funding {edge}/yr clears open hurdle",
            reason_codes=("funding_edge_clears_open_hurdle",),
            features=features,
        )

    @staticmethod
    def _no_or_unwind(
        state: CarryState,
        *,
        code: str,
        rationale: str,
        features: Mapping[str, float | None],
    ) -> CarryProposal:
        """When data is unusable: unwind if holding (safety), else no-trade."""
        action = CarryAction.unwind if state.position_open else CarryAction.no_trade
        return CarryProposal(
            action, rationale=rationale, reason_codes=(code,), features=dict(features)
        )
