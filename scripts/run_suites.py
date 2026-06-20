"""Backtest cross-family suites on the multi-symbol combined base and rank them.

Fetches the basket's klines **once** (the dashboard's per-job fetch would re-download for each
suite) and runs each suite through the OOS-gated combined backtest, then prints a ranked
comparison. Research/comparison only — no orders, nothing promoted.

The suite product is bounded so adding variants never explodes the run:

* ``--screen`` (default) first backtests each variant on its own (linear in the catalog), keeps
  the top ``--top`` per family by out-of-sample net profit, and only those combine — the
  anti-exponential "screen-then-combine" flow;
* ``--no-screen`` skips screening and just caps each family at ``--max-per-family`` enabled
  variants.

Examples::

    uv run python scripts/run_suites.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --start 2023-01-01
    uv run python scripts/run_suites.py --no-screen --max-per-family 2
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.backtest.multi_symbol import run_multi_symbol_oos
from crypto_trading_bot.dashboard.experiment_jobs import backtest_portfolio_manager
from crypto_trading_bot.data.carry_fetch import fetch_all_klines
from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline, Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.strategies.factory import build_strategy
from crypto_trading_bot.strategies.suites import (
    VariantScreenResult,
    all_variants,
    build_suite_from_config,
    enumerate_suites,
    select_viable_variants,
)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _screen_variants(
    candles_by_symbol: dict[str, list[Kline]],
    basket: list[str],
    top: int,
    *,
    starting_equity: Decimal,
) -> dict[str, list[str]]:
    """Backtest each variant individually and keep the top ``top`` per family (linear screen)."""
    results: list[VariantScreenResult] = []
    variants = all_variants()
    for i, v in enumerate(variants, 1):
        print(f"[screen {i}/{len(variants)}] {v.name}", file=sys.stderr)
        strategies = {s: build_strategy(v.strategy_name, v.config) for s in basket}
        res = run_multi_symbol_oos(
            manager=backtest_portfolio_manager(basket),
            strategies=strategies,
            candles_by_symbol=candles_by_symbol,
            trading_mode=TradingMode.backtest,
            starting_equity=starting_equity,
        )
        oos = res.out_of_sample.combined
        results.append(
            VariantScreenResult(
                variant=v.name,
                family=v.family,
                oos_net_profit=oos.net_profit,
                oos_passed=res.gate.passed,
                trade_count=oos.trade_count,
            )
        )
    return select_viable_variants(results, per_family=top)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Backtest every cross-family suite and rank them.")
    p.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--start", default="2021-01-01")
    p.add_argument("--end", default=None)
    p.add_argument("--pace", type=float, default=0.3)
    p.add_argument(
        "--starting-equity",
        type=Decimal,
        default=Decimal("100000"),
        help="backtest capital (large by default so min order size doesn't distort risk)",
    )
    p.add_argument(
        "--screen",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="screen each variant individually first, then combine only the top per family",
    )
    p.add_argument("--top", type=int, default=2, help="variants kept per family when screening")
    p.add_argument(
        "--max-per-family",
        type=int,
        default=2,
        help="hard cap on variants per family when NOT screening",
    )
    args = p.parse_args(argv)

    symbols = [validate_symbol(s) for s in args.symbols.split(",") if s.strip()]
    timeframe = Timeframe.from_string(args.timeframe)
    start = _parse_dt(args.start) or datetime(2021, 1, 1, tzinfo=UTC)
    end = _parse_dt(args.end) or datetime.now(UTC)

    print(f"Fetching {len(symbols)} symbols once ({timeframe.value})…", file=sys.stderr)
    candles_by_symbol: dict[str, list[Kline]] = {}
    for symbol in symbols:
        client = BybitPublicMarketData(category="linear", allowed_symbols={symbol})
        try:
            candles_by_symbol[symbol] = fetch_all_klines(
                client, symbol, timeframe, start=start, end=end, pace_seconds=args.pace
            )
        finally:
            client.close()
    candles_by_symbol = {s: c for s, c in candles_by_symbol.items() if len(c) > 1}
    if not candles_by_symbol:
        print("No usable kline data.", file=sys.stderr)
        return 1
    basket = list(candles_by_symbol)
    bars = {s: len(c) for s, c in candles_by_symbol.items()}
    print(f"Bars: {bars}", file=sys.stderr)

    if args.screen:
        viable = _screen_variants(
            candles_by_symbol, basket, args.top, starting_equity=args.starting_equity
        )
        print(f"Viable variants (top {args.top}/family): {viable}", file=sys.stderr)
        suites = enumerate_suites(only=viable or None, max_per_family=args.top)
    else:
        suites = enumerate_suites(max_per_family=args.max_per_family)
    rows: list[dict[str, object]] = []
    for i, suite in enumerate(suites, 1):
        print(f"[{i}/{len(suites)}] {suite.name}", file=sys.stderr)
        strategies = {symbol: build_suite_from_config(suite.variant_by_family) for symbol in basket}
        res = run_multi_symbol_oos(
            manager=backtest_portfolio_manager(basket),
            strategies=strategies,
            candles_by_symbol=candles_by_symbol,
            trading_mode=TradingMode.backtest,
            starting_equity=args.starting_equity,
        )
        rows.append(
            {
                "suite": suite.name,
                "trades": res.full.combined.trade_count,
                "net": float(res.full.combined.net_profit),
                "profit_factor": (
                    float(res.full.combined.profit_factor)
                    if res.full.combined.profit_factor is not None
                    else None
                ),
                "oos_trades": res.out_of_sample.combined.trade_count,
                "oos_net": float(res.out_of_sample.combined.net_profit),
                "oos_passed": res.gate.passed,
                "oos_failed": res.gate.failed_reasons,
            }
        )

    rows.sort(key=lambda r: r["oos_net"], reverse=True)  # type: ignore[arg-type,return-value]
    print(json.dumps({"symbols": basket, "bars": bars, "suites": rows}, indent=2, sort_keys=True))
    print(
        f"\n{'suite':<48}{'trades':>7}{'net':>10}{'PF':>7}{'OOSnet':>10}{'gate':>6}",
        file=sys.stderr,
    )
    for r in rows:
        pf = f"{r['profit_factor']:.2f}" if r["profit_factor"] is not None else "—"
        gate = "PASS" if r["oos_passed"] else "FAIL"
        print(
            f"{r['suite']!s:<48}{r['trades']:>7}{r['net']:>10.2f}{pf:>7}"
            f"{r['oos_net']:>10.2f}{gate:>6}",
            file=sys.stderr,
        )
    print(
        "\nNOTE: research/comparison only — combined OOS gate; nothing promoted to demo/live.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
