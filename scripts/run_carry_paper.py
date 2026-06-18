"""Paper-trade the funding carry over real Bybit history and report the track record.

End-to-end of slice 4b: fetches public funding + perp/spot 1h klines for a symbol, aligns
them into carry events, and drives them through the full chain — `FundingCarryStrategy`
proposes, the deterministic `RiskEngine` approves (`evaluate_carry`), and `PaperCarryBroker`
holds a single delta-neutral position and accrues funding. No real orders are placed.

This produces the kind of paper track record Gate B/C will want. It is research/simulation,
NOT authorization to trade; promotion still requires the validation gates. Example:

    uv run python scripts/run_carry_paper.py --symbol ETHUSDT --start 2021-01-01T00:00:00Z
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.execution.carry import (
    CarryRunConfig,
    CarryRunner,
    PaperCarryBroker,
    build_carry_events,
)
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.strategies.carry import CarryStrategyConfig, FundingCarryStrategy


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
    from crypto_trading_bot.exchange.bybit import BybitPublicMarketData

    p = argparse.ArgumentParser(description="Paper-trade the funding carry over Bybit history.")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--start", default="2021-01-01T00:00:00Z", help="ISO-8601 UTC")
    p.add_argument("--end", default=None, help="ISO-8601 UTC (default: now)")
    p.add_argument("--equity", default="100", help="starting paper equity USD")
    p.add_argument("--open-hurdle", default="0.05", help="min trailing net funding/yr to open")
    p.add_argument("--close-hurdle", default="0.02", help="unwind below this funding/yr")
    p.add_argument("--trailing-window", type=int, default=90, help="settlements in the edge window")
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

    events = build_carry_events(rates, perp_klines, spot_klines)
    if len(events) < 2:
        print(
            f"Only {len(events)} aligned carry events (funding={len(rates)}, "
            f"perp={len(perp_klines)}, spot={len(spot_klines)}) — widen the window.",
            file=sys.stderr,
        )
        return 1

    runner = CarryRunner(
        symbol=symbol,
        strategy=FundingCarryStrategy(
            CarryStrategyConfig(
                open_hurdle_annualized=Decimal(args.open_hurdle),
                close_hurdle_annualized=Decimal(args.close_hurdle),
            )
        ),
        risk_engine=RiskEngine(),
        broker=PaperCarryBroker(),
        config=CarryRunConfig(
            starting_equity=Decimal(args.equity), trailing_window=args.trailing_window
        ),
    )
    result = runner.run(events)
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))

    held_open = runner.broker.has_position()
    print(
        f"\nPaper carry {symbol}: {result.events} events, opened {result.opened}, "
        f"unwound {result.unwound}, rejected {result.rejected}; "
        f"funding collected = {float(result.funding_collected):.4f}, "
        f"fees = {float(result.fees_paid):.4f}, "
        f"realized net = {float(result.realized_net_pnl):.4f} on "
        f"{float(result.starting_equity):.2f} equity"
        f"{' (a position is still open)' if held_open else ''}.\n"
        "NOTE: paper simulation only — strategy proposed, risk approved, paper broker filled; "
        "NOT authorization to trade; promotion still requires the validation gates.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
