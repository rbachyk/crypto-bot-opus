"""Scan funding/basis carry across MANY Bybit symbols and rank them.

Works for *any* Bybit USDT-perp symbol (not just ETHUSDT). For each symbol it fetches public
funding history and runs the funding-carry analyzer; with ``--basis`` it also fetches perp +
spot klines and runs the full basis + financing pipeline (the all-in return on capital). It
then ranks symbols by the chosen metric so you can see whether a *basket* of carries clears
the risk-free hurdle when a single symbol's edge is marginal.

Read-only public data (no API key, no orders). This is research/ranking, NOT authorization to
trade; promotion to demo/live still requires the validation gates. Example:

    uv run python scripts/run_carry_scan.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --basis
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from crypto_trading_bot.analytics.basis_carry import analyze_basis_carry, build_basis_points
from crypto_trading_bot.analytics.carry_financing import apply_financing
from crypto_trading_bot.analytics.carry_persistence import store_carry_report
from crypto_trading_bot.analytics.funding_carry import analyze_funding_carry
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.domain.market_data import MarketDataError, Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def rank_rows(rows: list[dict[str, Any]], *, key: str) -> list[dict[str, Any]]:
    """Sort scan rows by ``key`` descending; rows missing the key sink to the bottom. Pure."""

    def sort_key(row: dict[str, Any]) -> tuple[int, Decimal]:
        value = row.get(key)
        if value is None:
            return (0, Decimal(0))
        return (1, Decimal(str(value)))

    return sorted(rows, key=sort_key, reverse=True)


def _scan_symbol(
    symbol: str,
    *,
    start: datetime,
    end: datetime,
    with_basis: bool,
    store: bool,
    pace: float,
) -> dict[str, Any]:
    """Analyze one symbol; never raises — failures are captured in the row's ``error``."""
    row: dict[str, Any] = {"symbol": symbol}
    perp = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
    spot = BybitPublicMarketData(category="spot", allowed_symbols={symbol})
    try:
        rates = fetch_all_funding(perp, symbol, start=start, end=end, pace_seconds=pace)
        if len(rates) < 2:
            row["error"] = f"only {len(rates)} funding settlements"
            return row
        funding = analyze_funding_carry(rates)
        row["n_settlements"] = funding.n_settlements
        row["funding_net_annualized"] = str(funding.static_net_annualized)
        row["pct_positive"] = str(funding.pct_positive)
        row["funding_edge"] = funding.edge_positive

        if with_basis:
            perp_klines = fetch_all_klines(
                perp, symbol, Timeframe.h1, start=start, end=end, pace_seconds=pace
            )
            spot_klines = fetch_all_klines(
                spot, symbol, Timeframe.h1, start=start, end=end, pace_seconds=pace
            )
            points = build_basis_points(rates, perp_klines, spot_klines)
            if len(points) < 2:
                row["basis_error"] = "no aligned spot data (symbol may lack a spot market)"
            else:
                basis = analyze_basis_carry(points, symbol=symbol)
                all_in = apply_financing(basis)
                row["basis_net_annualized"] = str(basis.total_net_annualized)
                row["return_on_capital"] = str(all_in.return_on_capital)
                row["excess_over_risk_free"] = str(all_in.excess_over_risk_free)
                row["all_in_survives"] = all_in.edge_survives_financing
                if store:
                    row["run_id"] = store_carry_report(
                        rates, basis, report_type="basis", extra={"all_in": all_in.to_dict()}
                    )
        elif store:
            row["run_id"] = store_carry_report(rates, funding, report_type="funding")
    except (MarketDataError, ValueError) as exc:
        row["error"] = str(exc)
    finally:
        perp.close()
        spot.close()
    return row


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rank funding/basis carry across Bybit symbols.")
    p.add_argument("--symbols", required=True, help="comma-separated, e.g. BTCUSDT,ETHUSDT,SOLUSDT")
    p.add_argument("--start", default="2021-01-01T00:00:00Z", help="ISO-8601 UTC")
    p.add_argument("--end", default=None, help="ISO-8601 UTC (default: now)")
    p.add_argument("--basis", action="store_true", help="also run basis + financing (slower)")
    p.add_argument(
        "--pace",
        type=float,
        default=0.3,
        help="seconds between API pages, to avoid Bybit rate limits (default 0.3)",
    )
    p.add_argument(
        "--store",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="persist each symbol's report (off by default for a scan)",
    )
    args = p.parse_args(argv)

    symbols = [validate_symbol(s) for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        print("No symbols given.", file=sys.stderr)
        return 1
    start = _parse_dt(args.start) or datetime(2021, 1, 1, tzinfo=UTC)
    end = _parse_dt(args.end) or datetime.now(UTC)

    rows = [
        _scan_symbol(
            s, start=start, end=end, with_basis=args.basis, store=args.store, pace=args.pace
        )
        for s in symbols
    ]
    rank_key = "excess_over_risk_free" if args.basis else "funding_net_annualized"
    ranked = rank_rows(rows, key=rank_key)
    print(json.dumps({"ranked_by": rank_key, "symbols": ranked}, indent=2, sort_keys=True))

    print(f"\nRanked by {rank_key} (descending):", file=sys.stderr)
    for r in ranked:
        if "error" in r:
            print(f"  {r['symbol']:<12} ERROR: {r['error']}", file=sys.stderr)
            continue
        funding = float(r.get("funding_net_annualized", 0)) * 100
        line = f"  {r['symbol']:<12} funding {funding:6.2f}%/yr"
        if "excess_over_risk_free" in r:
            roc = float(r["return_on_capital"]) * 100
            exc = float(r["excess_over_risk_free"]) * 100
            verdict = "OK" if r["all_in_survives"] else "no"
            line += f" | on-capital {roc:6.2f}%/yr | excess {exc:+6.2f}%/yr [{verdict}]"
        elif "basis_error" in r:
            line += f" | basis: {r['basis_error']}"
        print(line, file=sys.stderr)
    print(
        "\nNOTE: research/ranking only — NOT authorization to trade; promotion still requires "
        "the validation gates.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
