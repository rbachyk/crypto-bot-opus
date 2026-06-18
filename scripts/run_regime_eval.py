"""Measure the regime detector on real data — is it predictive, or just labelling?

Runs `analytics/regime_eval.py` over Bybit klines (downloaded or from a CSV) and prints, per
regime: how often it fires, its dwell time and the bar-to-bar flip rate (jitter), and the
**conditional forward return & vol** over the next N bars. The headline `signals` answer the
key questions: does `trend_up` precede higher forward return than `trend_down`? does
`volatility_expansion` precede higher forward vol than `volatility_compression`?

Research/measurement only — places no orders. Examples:

    uv run python scripts/run_regime_eval.py --symbol ETHUSDT --timeframe 1h --start 2023-01-01
    uv run python scripts/run_regime_eval.py --csv-file data/ETHUSDT_1m_linear.csv --timeframe 1m
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from crypto_trading_bot.analytics.regime_eval import evaluate_regimes, measure_transition_lag
from crypto_trading_bot.backtest.sources import load_klines_from_csv
from crypto_trading_bot.data.carry_fetch import fetch_all_klines
from crypto_trading_bot.domain.market_data import Kline, Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.features.regime_stable import StableRegimeDetector


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Measure regime-detector predictiveness.")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--start", default="2023-01-01T00:00:00Z")
    p.add_argument("--end", default=None)
    p.add_argument("--forward-bars", type=int, default=12, help="forward window for conditionals")
    p.add_argument("--csv-file", action="append", help="OHLCV CSV(s) instead of downloading")
    p.add_argument("--stable", action="store_true", help="use the hysteresis StableRegimeDetector")
    p.add_argument(
        "--confirm-bars", type=int, default=3, help="confirmation bars for --stable/--lag"
    )
    p.add_argument("--lag", action="store_true", help="also measure the hysteresis lag trade-off")
    args = p.parse_args(argv)

    symbol = validate_symbol(args.symbol)
    timeframe = Timeframe.from_string(args.timeframe)

    if args.csv_file:
        candles: list[Kline] = load_klines_from_csv(
            args.csv_file, symbol=symbol, timeframe=timeframe
        )
    else:
        start = _parse_dt(args.start) or datetime(2023, 1, 1, tzinfo=UTC)
        end = _parse_dt(args.end) or datetime.now(UTC)
        client = BybitPublicMarketData(allowed_symbols={symbol})
        try:
            candles = fetch_all_klines(client, symbol, timeframe, start=start, end=end)
        finally:
            client.close()

    detector = (
        StableRegimeDetector(RegimeDetector(), confirm_bars=args.confirm_bars)
        if args.stable
        else RegimeDetector()
    )
    try:
        report = evaluate_regimes(candles, detector=detector, forward_bars=args.forward_bars)
    except ValueError as exc:
        print(f"Cannot evaluate: {exc}", file=sys.stderr)
        return 1

    out: dict[str, object] = {"eval": report.to_dict()}
    if args.lag:
        out["lag"] = measure_transition_lag(
            candles, confirm_bars=args.confirm_bars, forward_bars=args.forward_bars
        )
    print(json.dumps(out, indent=2, sort_keys=True))

    sig = report.signals
    print(
        f"\nRegime eval {symbol} {timeframe.value}: {report.bars_classified} bars, "
        f"flip rate = {report.flip_rate:.2%} (bar-to-bar regime changes).\n"
        f"trend_up - trend_down forward return = {sig['trend_up_minus_down_fwd_return']} "
        "(>0 means trend regimes are directionally predictive).\n"
        f"expansion - compression forward vol = {sig['expansion_minus_compression_fwd_vol']} "
        "(>0 means expansion really precedes higher vol).",
        file=sys.stderr,
    )
    if args.lag:
        lag = out["lag"]
        assert isinstance(lag, dict)
        print(
            f"LAG: +{lag['design_latency_bars']} bars design latency; "
            f"noise suppression {lag['noise_suppression']:.0%} "
            f"({lag['confirmed_transitions']}/{lag['raw_transitions']} transitions kept); "
            f"post-confirm fwd return trend_up={lag['post_confirm_fwd_return_trend_up']}, "
            f"trend_down={lag['post_confirm_fwd_return_trend_down']} "
            "(sign persists => catches the move late, not after it ends).",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
