"""DB-backed Bybit **demo** carry loop — one decision cycle per funding settlement (Gate C).

Wires the full chain on real demo state: fetch the trailing funding window + prices, read the
**real exchange perp position** (so a stateless invocation knows whether it is holding), then
`FundingCarryStrategy` proposes → `RiskEngine.evaluate_carry` approves → `CarryDemoBroker`
places real demo orders, recording everything to the database. Finally it reconciles.

Bybit demo has **no spot**, so the spot leg is *simulated* (`spot_client=None`): the perp leg
is a real demo order, the spot leg is modeled. The on-exchange position is therefore a naked
perp — this validates execution mechanics, not a true hedge, until a spot-capable venue.

Safe by default: ``--no-place`` (the default) runs strategy + risk + reconcile but places NO
orders. ``--place`` actually submits demo orders. Loads ``.env.opus`` (demo creds). Examples:

    uv run python scripts/run_carry_demo_loop.py                # one dry cycle (no orders)
    uv run python scripts/run_carry_demo_loop.py --place        # actually place a demo perp order
    uv run python scripts/run_carry_demo_loop.py --watch 28800  # loop every 8h (one process)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import Environment, TradingMode
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.execution.carry_demo_broker import CarryDemoBroker
from crypto_trading_bot.execution.carry_demo_runner import CarryDemoRunner
from crypto_trading_bot.execution.recorder import OperationalRecorder
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState
from crypto_trading_bot.strategies.carry import (
    CarryAction,
    CarryState,
    CarryStrategyConfig,
    FundingCarryStrategy,
)


def _one_cycle(
    *,
    settings: Settings,
    symbol: str,
    perp_client: BybitDemoExecutionClient,
    public: BybitPublicMarketData,
    spot_public: BybitPublicMarketData,
    database: Database | None,
    place: bool,
    equity: Decimal,
    window: int,
) -> dict[str, object]:
    """Run one strategy → risk → (demo) broker cycle. Reads the exchange for hold/unwind state."""
    end = datetime.now(UTC)
    rates = fetch_all_funding(public, symbol, start=end - timedelta(days=60), end=end)
    perp_k = fetch_all_klines(public, symbol, Timeframe.h1, start=end - timedelta(days=2), end=end)
    spot_k = fetch_all_klines(
        spot_public, symbol, Timeframe.h1, start=end - timedelta(days=2), end=end
    )
    if len(rates) < 2 or not perp_k:
        return {"error": f"insufficient data (funding={len(rates)}, perp={len(perp_k)})"}

    perp_price = perp_k[-1].close
    spot_price = spot_k[-1].close if spot_k else perp_price
    basis_bps = (perp_price - spot_price) / spot_price * Decimal("10000")

    # Real exchange position decides whether we are holding (stateless-invocation safe).
    exch_positions = perp_client.get_positions(symbol=symbol)
    position_open = any(p.is_open for p in exch_positions)

    state = CarryState(
        recent_funding=rates[-window:], basis_bps=basis_bps, position_open=position_open
    )
    strategy = FundingCarryStrategy(CarryStrategyConfig())
    proposal = strategy.propose(state)
    result: dict[str, object] = {
        "time": end.isoformat(),
        "action": str(proposal.action),
        "reason_codes": list(proposal.reason_codes),
        "position_open_on_exchange": position_open,
        "basis_bps": str(basis_bps),
        "funding_settlements": len(rates),
        "placed": False,
    }

    if not place or database is None:
        result["note"] = "dry run (--no-place): no orders submitted"
        return result

    # --- place real demo orders (perp real, spot simulated) ------------------
    with database.session() as session:
        recorder = OperationalRecorder(session, trading_mode=settings.trading_mode.value)
        broker = CarryDemoBroker(
            symbol=symbol,
            perp_client=perp_client,
            spot_client=None,  # Bybit demo has no spot → simulated leg
            recorder=recorder,
            bot_instance_id=settings.bot_instance_id,
            order_prefix=settings.order_client_id_prefix,
        )
        runner = CarryDemoRunner(
            symbol=symbol,
            strategy=strategy,
            risk_engine=RiskEngine.from_settings(settings),
            broker=broker,
            bot_instance_id=settings.bot_instance_id,
        )
        if proposal.action == CarryAction.unwind and position_open:
            flat = broker.flatten()  # closes the real exchange perp (reduce-only)
            result["placed"] = True
            result["flatten"] = flat
        else:
            step = runner.step(state, account=AccountState.fresh(equity), perp_price=perp_price)
            result["placed"] = bool(step.opened and step.opened.opened)
            result["rejected_reason"] = step.rejected_reason
            result["reconcile"] = runner.reconcile().to_dict()
        session.commit()
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DB-backed Bybit demo carry loop (Gate C).")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--env-file", default=".env.opus")
    p.add_argument("--equity", default="100")
    p.add_argument("--window", type=int, default=90, help="trailing funding settlements")
    p.add_argument("--place", action="store_true", help="actually place demo orders (default off)")
    p.add_argument("--watch", type=int, default=0, help="loop every N seconds (0 = one cycle)")
    args = p.parse_args(argv)

    settings = Settings(_env_file=args.env_file)  # type: ignore[call-arg]
    if settings.environment == Environment.mainnet:
        print("Refusing: environment is mainnet.", file=sys.stderr)
        return 2
    if not settings.has_demo_credentials or settings.trading_mode != TradingMode.bybit_demo:
        print("Demo creds missing or TRADING_MODE != bybit_demo.", file=sys.stderr)
        return 2
    # Demo master switch (P2P): --place requires demo explicitly enabled (off by default).
    if args.place and not settings.enable_demo_trading:
        print("Refusing --place: ENABLE_DEMO_TRADING is not true (demo disabled by default).",
              file=sys.stderr)
        return 2

    symbol = validate_symbol(args.symbol)
    perp = BybitDemoExecutionClient.from_settings(settings)
    public = BybitPublicMarketData(allowed_symbols={symbol})
    spot_public = BybitPublicMarketData(category="spot", allowed_symbols={symbol})
    database: Database | None = None
    if args.place:  # the DB is only needed when actually recording orders
        try:
            database = Database.from_settings(settings)
        except ValueError as exc:
            print(f"Database not configured (needed for --place): {exc}", file=sys.stderr)
            return 2

    try:
        while True:
            result = _one_cycle(
                settings=settings,
                symbol=symbol,
                perp_client=perp,
                public=public,
                spot_public=spot_public,
                database=database,
                place=args.place,
                equity=Decimal(args.equity),
                window=args.window,
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            if args.watch <= 0:
                break
            time.sleep(args.watch)
    finally:
        perp.close()
        public.close()
        spot_public.close()
        if database is not None:
            database.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
