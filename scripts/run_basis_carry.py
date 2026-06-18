"""Basis-carry edge check — does the funding edge survive the spot leg's basis?

Fetches Bybit **public** funding history + perp (linear) and spot 1h klines (no API key),
aligns them at funding settlements, and runs the pure two-leg analyzer
(`analytics/basis_carry.py`). Reports the full delta-neutral net yield = funding + basis
convergence - setup - rebalancing, plus a basis-stress case (forced exit at the worst basis).

This is slice 3 of the carry research: the make-or-break check before any execution. It
places no orders and is not authorization to trade. Example:

    uv run python scripts/run_basis_carry.py --symbol ETHUSDT --start 2021-01-01T00:00:00Z
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.analytics.basis_carry import (
    BasisCarryConfig,
    analyze_basis_carry,
    build_basis_points,
)
from crypto_trading_bot.analytics.carry_financing import FinancingConfig, apply_financing
from crypto_trading_bot.analytics.carry_persistence import store_carry_report
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Basis-carry edge check (Bybit public data).")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--start", default="2021-01-01T00:00:00Z", help="ISO-8601 UTC")
    p.add_argument("--end", default=None, help="ISO-8601 UTC (default: now)")
    p.add_argument("--taker-fee-bps", default="5.5")
    p.add_argument("--half-spread-bps", default="1")
    p.add_argument("--slippage-bps", default="2")
    p.add_argument("--rebalances-per-year", type=int, default=52)
    p.add_argument("--rebalance-fraction", default="0.05")
    p.add_argument("--risk-free-apr", default="0.04", help="cost-of-capital benchmark")
    p.add_argument("--perp-margin-fraction", default="0.5", help="margin+buffer per notional")
    p.add_argument("--asset-borrow-apr", default="0", help="reverse carry only")
    p.add_argument(
        "--store",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="--no-store just prints the report (no DB required)",
    )
    args = p.parse_args(argv)

    symbol = validate_symbol(args.symbol)
    start = _parse_dt(args.start) or datetime(2021, 1, 1, tzinfo=UTC)
    end = _parse_dt(args.end) or datetime.now(UTC)

    perp = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
    spot = BybitPublicMarketData(category="spot", allowed_symbols={symbol})
    try:
        rates = fetch_all_funding(perp, symbol, start=start, end=end)
        perp_klines = fetch_all_klines(perp, symbol, Timeframe.h1, start=start, end=end)
        spot_klines = fetch_all_klines(spot, symbol, Timeframe.h1, start=start, end=end)
    finally:
        perp.close()
        spot.close()

    points = build_basis_points(rates, perp_klines, spot_klines)
    if len(points) < 2:
        print(
            f"Only {len(points)} aligned settlements (funding={len(rates)}, "
            f"perp={len(perp_klines)}, spot={len(spot_klines)}) — widen the window.",
            file=sys.stderr,
        )
        return 1

    report = analyze_basis_carry(
        points,
        symbol=symbol,
        config=BasisCarryConfig(
            taker_fee_bps=Decimal(args.taker_fee_bps),
            half_spread_bps=Decimal(args.half_spread_bps),
            slippage_bps=Decimal(args.slippage_bps),
            rebalances_per_year=args.rebalances_per_year,
            rebalance_fraction=Decimal(args.rebalance_fraction),
        ),
    )
    all_in = apply_financing(
        report,
        config=FinancingConfig(
            risk_free_apr=Decimal(args.risk_free_apr),
            perp_margin_fraction=Decimal(args.perp_margin_fraction),
            asset_borrow_apr=Decimal(args.asset_borrow_apr),
        ),
    )
    d = report.to_dict()
    d["all_in"] = all_in.to_dict()
    print(json.dumps(d, indent=2, sort_keys=True))

    run_id: str | None = None
    if args.store:
        try:
            run_id = store_carry_report(
                rates, report, report_type="basis", extra={"all_in": all_in.to_dict()}
            )
        except ValueError as exc:
            print(f"Configuration error (use --no-store to skip the DB): {exc}", file=sys.stderr)
            return 2

    base = "SURVIVES" if report.edge_survives_basis else "FAILS"
    stress = "SURVIVES" if report.edge_survives_basis_stress else "FAILS"
    fin = "SURVIVES" if all_in.edge_survives_financing else "FAILS"
    print(
        f"\nBasis carry {base} base / {stress} stress: "
        f"net annualized = {float(report.total_net_annualized) * 100:.2f}%/yr "
        f"(funding {float(report.funding_annualized) * 100:.2f}% + "
        f"basis {float(report.basis_annualized) * 100:.2f}% - "
        f"rebalance {float(report.rebalance_drag_annualized) * 100:.2f}%); "
        f"stress net = {float(report.total_net_annualized_stress) * 100:.2f}%/yr; "
        f"mean basis = {float(report.mean_basis_bps):.2f} bps "
        f"(min {float(report.min_basis_bps):.1f} / max {float(report.max_basis_bps):.1f}).\n"
        f"All-in {fin} financing: return on capital = "
        f"{float(all_in.return_on_capital) * 100:.2f}%/yr "
        f"(capital {float(all_in.capital_multiple):.2f}x notional), "
        f"excess over {float(all_in.risk_free_apr) * 100:.1f}% risk-free = "
        f"{float(all_in.excess_over_risk_free) * 100:.2f}%/yr "
        f"(stress {float(all_in.excess_over_risk_free_stress) * 100:.2f}%/yr).\n"
        f"{'stored run_id=' + run_id if run_id else 'not stored (--no-store)'}.\n"
        "NOTE: research only — financing is a conservative cost-of-capital estimate; NOT "
        "authorization to trade; promotion still requires the validation gates.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
