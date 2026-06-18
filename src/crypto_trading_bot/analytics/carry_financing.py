"""All-in carry economics — return on **deployed capital**, net of financing.

Slices 1/3 measured the carry edge as a fraction of **notional** (funding + basis -
transaction costs). That is necessary but flattering: a delta-neutral carry ties up *more*
than one notional of capital — you buy the spot leg outright **and** must post/keep margin
against the short perp so it is not liquidated on an adverse move. The honest question for
sizing is therefore **return on deployed capital vs. the risk-free alternative**, because the
same capital could sit in USDT earning a (near) risk-free yield with no execution risk.

This module converts a notional-based :class:`~crypto_trading_bot.analytics.basis_carry`
result into:

* ``return_on_capital`` = notional net yield / capital multiple, where
  ``capital_multiple = spot_capital_fraction + perp_margin_fraction``;
* ``excess_over_risk_free`` = return on capital - the risk-free APR.

``edge_survives_financing`` is True only when the carry beats holding cash. ``asset_borrow_apr``
covers the **reverse** carry (short spot / long perp), where the asset must be borrowed; it is
zero for the standard long-spot/short-perp positive-funding carry.

Pure and deterministic (no I/O). This is the last cost layer before any execution work — a
positive verdict here is the green light for a *gated, demo-first* carry strategy; a negative
one means the capital is better left in cash.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.basis_carry import BasisCarryReport
from crypto_trading_bot.serialization import decimal_str


@dataclass(frozen=True)
class FinancingConfig:
    """Capital + financing assumptions for a delta-neutral carry (fractions / APRs).

    Defaults are deliberately conservative: a full-notional spot leg, a half-notional margin
    buffer on the perp short, and a 4%/yr risk-free benchmark for the cost of capital.
    """

    risk_free_apr: Decimal = Decimal("0.04")
    spot_capital_fraction: Decimal = Decimal("1")  # spot leg bought outright
    perp_margin_fraction: Decimal = Decimal("0.5")  # margin + liquidation buffer on the short
    asset_borrow_apr: Decimal = Decimal("0")  # reverse carry only (borrow the asset)

    @property
    def capital_multiple(self) -> Decimal:
        """Capital deployed per unit of notional."""
        return self.spot_capital_fraction + self.perp_margin_fraction


@dataclass(frozen=True)
class AllInCarryReport:
    symbol: str
    capital_multiple: Decimal
    risk_free_apr: Decimal
    asset_borrow_apr: Decimal
    # notional-based inputs (echoed from the basis report)
    net_annualized_notional: Decimal
    net_annualized_notional_stress: Decimal
    # capital-based outputs
    return_on_capital: Decimal
    return_on_capital_stress: Decimal
    excess_over_risk_free: Decimal
    excess_over_risk_free_stress: Decimal
    edge_survives_financing: bool
    edge_survives_financing_stress: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "capital_multiple": decimal_str(self.capital_multiple),
            "risk_free_apr": decimal_str(self.risk_free_apr),
            "asset_borrow_apr": decimal_str(self.asset_borrow_apr),
            "net_annualized_notional": decimal_str(self.net_annualized_notional),
            "net_annualized_notional_stress": decimal_str(self.net_annualized_notional_stress),
            "return_on_capital": decimal_str(self.return_on_capital),
            "return_on_capital_stress": decimal_str(self.return_on_capital_stress),
            "excess_over_risk_free": decimal_str(self.excess_over_risk_free),
            "excess_over_risk_free_stress": decimal_str(self.excess_over_risk_free_stress),
            "edge_survives_financing": self.edge_survives_financing,
            "edge_survives_financing_stress": self.edge_survives_financing_stress,
        }


def apply_financing(
    basis: BasisCarryReport, *, config: FinancingConfig | None = None
) -> AllInCarryReport:
    """Convert a notional-based basis report into a capital-based, financing-net verdict.

    Pure/deterministic. ``capital_multiple`` must be positive (you always deploy the spot
    leg, so the default cannot be zero).
    """
    cfg = config or FinancingConfig()
    multiple = cfg.capital_multiple
    if multiple <= 0:
        raise ValueError("capital_multiple must be positive (deploys at least the spot leg)")

    def on_capital(net_notional: Decimal) -> Decimal:
        # Asset borrow (reverse carry) is a drag on the notional return before scaling.
        return (net_notional - cfg.asset_borrow_apr) / multiple

    roc = on_capital(basis.total_net_annualized)
    roc_stress = on_capital(basis.total_net_annualized_stress)
    excess = roc - cfg.risk_free_apr
    excess_stress = roc_stress - cfg.risk_free_apr

    return AllInCarryReport(
        symbol=basis.symbol,
        capital_multiple=multiple,
        risk_free_apr=cfg.risk_free_apr,
        asset_borrow_apr=cfg.asset_borrow_apr,
        net_annualized_notional=basis.total_net_annualized,
        net_annualized_notional_stress=basis.total_net_annualized_stress,
        return_on_capital=roc,
        return_on_capital_stress=roc_stress,
        excess_over_risk_free=excess,
        excess_over_risk_free_stress=excess_stress,
        edge_survives_financing=excess > 0,
        edge_survives_financing_stress=excess_stress > 0,
    )
