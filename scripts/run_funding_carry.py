"""Funding-carry edge check — does ETHUSDT perpetual funding pay after costs?

Fetches Bybit **public** funding-rate history (no API key) and runs the pure carry
analyzer (`analytics/funding_carry.py`): the delta-neutral "Gate A for carry". Prints
annualized gross/net yield for a static short-perp hold + an always-collect ceiling, the
share of positive settlements, and the worst adverse-funding drawdown.

This proves (or rules out) the *funding* edge before any execution is built. It places no
orders and is not authorization to trade. Example:

    uv run python scripts/run_funding_carry.py --symbol ETHUSDT --start 2021-01-01T00:00:00Z
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from crypto_trading_bot.analytics.carry_persistence import store_carry_report
from crypto_trading_bot.analytics.funding_carry import FundingCarryConfig, analyze_funding_carry
from crypto_trading_bot.data.carry_fetch import fetch_all_funding
from crypto_trading_bot.domain.market_data import validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Funding-carry edge check (Bybit public funding).")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--start", default="2021-01-01T00:00:00Z", help="ISO-8601 UTC")
    p.add_argument("--end", default=None, help="ISO-8601 UTC (default: now)")
    p.add_argument("--interval-hours", type=int, default=8)
    p.add_argument("--taker-fee-bps", default="5.5")
    p.add_argument("--half-spread-bps", default="1")
    p.add_argument("--slippage-bps", default="2")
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

    client = BybitPublicMarketData(allowed_symbols={symbol})
    try:
        rates = fetch_all_funding(
            client, symbol, start=start, end=end, interval_hours=args.interval_hours
        )
    finally:
        client.close()

    if len(rates) < 2:
        print(f"Only {len(rates)} funding settlements fetched — widen the window.", file=sys.stderr)
        return 1

    from decimal import Decimal

    report = analyze_funding_carry(
        rates,
        config=FundingCarryConfig(
            taker_fee_bps=Decimal(args.taker_fee_bps),
            half_spread_bps=Decimal(args.half_spread_bps),
            slippage_bps=Decimal(args.slippage_bps),
        ),
    )
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    d = report.to_dict()

    run_id: str | None = None
    if args.store:
        try:
            run_id = store_carry_report(rates, report, report_type="funding")
        except ValueError as exc:
            print(f"Configuration error (use --no-store to skip the DB): {exc}", file=sys.stderr)
            return 2

    verdict = "POSITIVE carry edge" if report.edge_positive else "NO positive carry edge"
    print(
        f"\n{verdict}: static net annualized = {d['static']['net_annualized']} "
        f"({float(report.static_net_annualized) * 100:.2f}%/yr), "
        f"positive settlements = {float(report.pct_positive) * 100:.1f}%, "
        f"funding drawdown = {d['static']['max_drawdown']}.\n"
        f"{'stored run_id=' + run_id if run_id else 'not stored (--no-store)'}.\n"
        "NOTE: edge check only (no spot-perp basis / rebalancing yet) — NOT authorization "
        "to trade; promotion still requires the validation gates.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
