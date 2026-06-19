"""Validate the funding-carry edge — walk-forward + cost sensitivity (the missing gates).

Fetches Bybit **public** funding history (no API key) and answers the two questions a single
full-window net-annualized number cannot:

* is the edge **time-stable** (positive across consecutive out-of-sample folds, not one slice)?
* does it **survive higher costs** (what cost multiple breaks even)?

Research evidence only — places no orders, not authorization to trade. Example::

    uv run python scripts/run_carry_validate.py --symbols ETHUSDT,BTCUSDT,SOLUSDT --folds 8
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from crypto_trading_bot.analytics.basis_carry import build_basis_points
from crypto_trading_bot.analytics.carry_validation import (
    validate_all_in_carry,
    validate_funding_carry,
)
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _fmt_pct(x: str) -> str:
    return f"{float(x) * 100:+.2f}%/yr"


def _validate_basis(symbol: str, start, end, args, results: list[dict]) -> None:
    """All-in (funding + basis + financing) walk-forward for one symbol."""
    perp = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
    spot = BybitPublicMarketData(category="spot", allowed_symbols={symbol})
    try:
        pace = args.pace
        h1 = Timeframe.h1
        rates = fetch_all_funding(perp, symbol, start=start, end=end, pace_seconds=pace)
        perp_k = fetch_all_klines(perp, symbol, h1, start=start, end=end, pace_seconds=pace)
        spot_k = fetch_all_klines(spot, symbol, h1, start=start, end=end, pace_seconds=pace)
    finally:
        perp.close()
        spot.close()
    points = build_basis_points(rates, perp_k, spot_k)
    if len(points) < 2 * args.folds:
        print(f"{symbol}: only {len(points)} aligned points — skipping.", file=sys.stderr)
        return
    v = validate_all_in_carry(points, symbol=symbol, n_folds=args.folds)
    results.append(v)
    wf = v["all_in_walk_forward"]
    print(f"\n=== {symbol} === ALL-IN ({wf['n_folds']} folds, {len(points)} aligned points)",
          file=sys.stderr)
    print(
        f"  full return on capital : {_fmt_pct(wf['full_return_on_capital'])}, "
        f"excess over risk-free : {_fmt_pct(wf['full_excess'])}",
        file=sys.stderr,
    )
    print(
        f"  walk-forward excess    : {wf['folds_positive']}/{wf['n_folds']} folds beat cash "
        f"({float(wf['fraction_positive']) * 100:.0f}%), mean {_fmt_pct(wf['mean_excess'])}, "
        f"worst {_fmt_pct(wf['min_excess'])}  [{'ROBUST' if wf['robust'] else 'FRAGILE'}]",
        file=sys.stderr,
    )
    print(
        "  per-fold excess        : "
        + ", ".join(_fmt_pct(f["excess_over_risk_free"]) for f in wf["folds"]),
        file=sys.stderr,
    )
    verdict = "PASS" if v["passed"] else "FAIL"
    print(f"  VERDICT                : {verdict} — {v['reason']}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Walk-forward + cost-sensitivity validation for carry.")
    p.add_argument("--symbols", default="ETHUSDT")
    p.add_argument("--start", default="2021-01-01T00:00:00Z")
    p.add_argument("--end", default=None)
    p.add_argument("--folds", type=int, default=8)
    p.add_argument("--pace", type=float, default=0.2)
    p.add_argument(
        "--basis",
        action="store_true",
        help="all-in walk-forward: funding + basis + financing vs risk-free (fetches spot klines)",
    )
    args = p.parse_args(argv)

    symbols = [validate_symbol(s) for s in args.symbols.split(",") if s.strip()]
    start = _parse_dt(args.start) or datetime(2021, 1, 1, tzinfo=UTC)
    end = _parse_dt(args.end) or datetime.now(UTC)

    results: list[dict] = []
    for symbol in symbols:
        if args.basis:
            _validate_basis(symbol, start, end, args, results)
            continue
        client = BybitPublicMarketData(allowed_symbols={symbol})
        try:
            rates = fetch_all_funding(
                client, symbol, start=start, end=end, pace_seconds=args.pace
            )
        finally:
            client.close()
        if len(rates) < 2 * args.folds:
            print(f"{symbol}: only {len(rates)} settlements — skipping.", file=sys.stderr)
            continue
        v = validate_funding_carry(rates, n_folds=args.folds)
        results.append(v)

        wf, cs = v["walk_forward"], v["cost_sensitivity"]
        print(f"\n=== {symbol} === ({wf['n_folds']} folds, full window)", file=sys.stderr)
        print(
            f"  full-window net : {_fmt_pct(wf['full_net_annualized'])}",
            file=sys.stderr,
        )
        print(
            f"  walk-forward    : {wf['folds_positive']}/{wf['n_folds']} folds positive "
            f"({float(wf['fraction_positive']) * 100:.0f}%), "
            f"mean {_fmt_pct(wf['mean_net_annualized'])}, "
            f"worst {_fmt_pct(wf['min_net_annualized'])}  "
            f"[{'ROBUST' if wf['robust'] else 'FRAGILE'}]",
            file=sys.stderr,
        )
        be = cs["breakeven_multiple"]
        print(
            f"  cost breakeven  : {be + 'x' if be else 'never positive'} "
            f"(needs ≥{cs['survives_multiple']}x)  "
            f"[{'ROBUST' if cs['robust'] else 'FRAGILE'}]",
            file=sys.stderr,
        )
        print(
            "  per-fold net    : "
            + ", ".join(_fmt_pct(f['net_annualized']) for f in wf['folds']),
            file=sys.stderr,
        )
        print(f"  VERDICT         : {'PASS' if v['passed'] else 'FAIL'} — {v['reasons'][0]}",
              file=sys.stderr)

    print(json.dumps({"results": results}, indent=2, sort_keys=True))
    print(
        "\nNOTE: funding-only validation. PASS here is necessary, not sufficient — basis drift + "
        "financing (slices 3-4) and a real demo run are the next gates. No orders placed.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
