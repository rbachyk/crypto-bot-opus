"""Bybit **demo** carry probe — read-only connectivity + one decision cycle (Gate C).

Validates demo API auth, checks spot availability, fetches the trailing funding window +
current prices, and runs ONE strategy -> risk decision, printing what it *would* do. It places
**no orders** — actual order placement goes through ``CarryDemoRunner`` (which records to the
DB). Demo only — the client hard-refuses a mainnet environment.

    uv run python scripts/run_carry_demo.py

Loads ``.env.opus`` by default (ENVIRONMENT=demo, TRADING_MODE=bybit_demo, demo creds).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.domain.enums import Environment, TradingMode
from crypto_trading_bot.domain.market_data import Timeframe, validate_symbol
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData
from crypto_trading_bot.exchange.bybit.demo import BybitDemoExecutionClient
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, CarryRiskProposal
from crypto_trading_bot.strategies.carry import (
    CarryAction,
    CarryLeg,
    CarryState,
    FundingCarryStrategy,
)


def _perp_spot_demo_clients(
    settings: Settings,
) -> tuple[BybitDemoExecutionClient, BybitDemoExecutionClient]:
    perp = BybitDemoExecutionClient.from_settings(settings)  # category=linear
    spot = BybitDemoExecutionClient(
        perp.rest, category="spot", order_prefix=settings.order_client_id_prefix
    )
    return perp, spot


def _leg_side(leg: CarryLeg):
    from crypto_trading_bot.domain.enums import PositionSide

    return PositionSide.short if leg == CarryLeg.short_perp_long_spot else PositionSide.long


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Bybit demo carry connectivity + decision test.")
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--env-file", default=".env.opus")
    p.add_argument("--lookback-days", type=int, default=45, help="trailing funding window")
    p.add_argument("--equity", default="100", help="paper equity for sizing the decision")
    args = p.parse_args(argv)

    settings = Settings(_env_file=args.env_file)  # type: ignore[call-arg]
    out: dict[str, object] = {"env_file": args.env_file, "symbol": args.symbol}

    if settings.environment == Environment.mainnet:
        print("Refusing: environment is mainnet.", file=sys.stderr)
        return 2
    out["environment"] = settings.environment.value
    out["trading_mode"] = settings.trading_mode.value
    out["has_demo_credentials"] = settings.has_demo_credentials
    if not settings.has_demo_credentials or settings.trading_mode != TradingMode.bybit_demo:
        print(json.dumps(out, indent=2, sort_keys=True))
        print(
            "Demo creds missing or TRADING_MODE != bybit_demo — set them in the env file.",
            file=sys.stderr,
        )
        return 2

    symbol = validate_symbol(args.symbol)
    perp, spot = _perp_spot_demo_clients(settings)
    public = BybitPublicMarketData(allowed_symbols={symbol})
    spot_public = BybitPublicMarketData(category="spot", allowed_symbols={symbol})

    # --- 1) authenticated connectivity (read-only) -----------------------
    connectivity: dict[str, object] = {}
    try:
        perp_pos = perp.get_positions(symbol=symbol)
        connectivity["perp_auth_ok"] = True
        connectivity["perp_open_positions"] = sum(1 for x in perp_pos if x.is_open)
    except Exception as exc:
        connectivity["perp_auth_ok"] = False
        connectivity["perp_error"] = str(exc)
    try:
        spot_pos = spot.get_positions(symbol=symbol)
        connectivity["spot_auth_ok"] = True
        connectivity["spot_open_positions"] = sum(1 for x in spot_pos if x.is_open)
    except Exception as exc:
        connectivity["spot_auth_ok"] = False
        connectivity["spot_error"] = str(exc)
        connectivity["spot_hint"] = "demo account may not have spot enabled (use simulated spot)"
    out["connectivity"] = connectivity

    # --- 2) market snapshot (public) -------------------------------------
    end = datetime.now(UTC)
    start = end - timedelta(days=args.lookback_days)
    rates = fetch_all_funding(public, symbol, start=start, end=end)
    perp_k = fetch_all_klines(public, symbol, Timeframe.h1, start=end - timedelta(days=2), end=end)
    spot_k = fetch_all_klines(
        spot_public, symbol, Timeframe.h1, start=end - timedelta(days=2), end=end
    )
    perp.close()
    public.close()
    spot_public.close()

    if len(rates) < 2 or not perp_k:
        out["error"] = f"insufficient market data (funding={len(rates)}, perp_klines={len(perp_k)})"
        print(json.dumps(out, indent=2, sort_keys=True))
        return 1

    perp_price = perp_k[-1].close
    spot_price = spot_k[-1].close if spot_k else perp_price
    basis_bps = (perp_price - spot_price) / spot_price * Decimal("10000")

    # --- 3) one strategy -> risk decision (no orders unless --place) -----
    strategy = FundingCarryStrategy()
    state = CarryState(recent_funding=rates, basis_bps=basis_bps, position_open=False)
    proposal = strategy.propose(state)
    decision: dict[str, object] = {
        "action": str(proposal.action),
        "leg": str(proposal.leg) if proposal.leg else None,
        "reason_codes": list(proposal.reason_codes),
        "funding_settlements": len(rates),
        "basis_bps": str(basis_bps),
    }

    if proposal.action == CarryAction.open_carry and proposal.leg is not None:
        risk = RiskEngine.from_settings(settings).evaluate_carry(
            CarryRiskProposal(
                symbol=symbol,
                leg_side=_leg_side(proposal.leg),
                reference_price=perp_price,
                strategy_name=strategy.name,
            ),
            AccountState.fresh(Decimal(args.equity)),
        )
        decision["risk_approved"] = risk.approved
        decision["risk_reason"] = risk.reason.value if risk.reason else None
        decision["sized_quantity"] = str(risk.approved_quantity) if risk.approved_quantity else None
    out["decision"] = decision
    out["placed"] = "read-only probe (no orders placed)"

    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
