"""Live signals for the daily universe health check (P2L).

Turns public, read-only market signals (24h quote volume + which frozen-universe symbols have gone
inactive) into :class:`SymbolHealthInput`s for :mod:`crypto_trading_bot.research.universe_health`.
The turnover provider is injectable so tests are offline and deterministic; production passes the
public Bybit tickers fetch. This never re-selects the universe and never places orders.

If no live data is available (offline / fetch error), the inputs carry no liquidity judgement -
symbols read healthy rather than being falsely disabled.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from crypto_trading_bot.research.universe_health import SymbolHealthInput

# A provider returns {symbol: 24h quote volume (turnover)}; empty means "no live data".
TurnoverProvider = Callable[[], dict[str, float]]


@dataclass(frozen=True)
class LiveLiquiditySignals:
    turnover_24h: dict[str, Decimal]
    inactive_symbols: frozenset[str]
    stale_symbols: frozenset[str]

    @property
    def has_live_data(self) -> bool:
        return bool(self.turnover_24h)


def fetch_live_signals(
    symbols: Sequence[str], turnover_provider: TurnoverProvider
) -> LiveLiquiditySignals:
    """Best-effort live signals. A provider error or empty result yields a no-judgement snapshot."""
    try:
        raw = turnover_provider() or {}
    except Exception:  # network/parse errors must never break the panel
        raw = {}
    turnover: dict[str, Decimal] = {}
    for sym, val in raw.items():
        try:
            turnover[str(sym)] = Decimal(str(val))
        except (InvalidOperation, TypeError, ValueError):
            continue
    if not turnover:
        return LiveLiquiditySignals(
            turnover_24h={}, inactive_symbols=frozenset(), stale_symbols=frozenset()
        )
    # A frozen-universe symbol absent from the live tickers has left the market -> inactive.
    inactive = frozenset(s for s in symbols if s not in turnover)
    return LiveLiquiditySignals(
        turnover_24h=turnover, inactive_symbols=inactive, stale_symbols=frozenset()
    )


def build_health_inputs(
    symbols: Sequence[str],
    baselines: dict[str, float],
    signals: LiveLiquiditySignals,
) -> list[SymbolHealthInput]:
    """Map frozen-universe symbols + their baseline volume + live signals into health inputs.

    A symbol with no live 24h number gets a zero baseline so the liquidity-drop rule abstains
    (no false 'disabled') - only symbols we actually have a live reading for are judged on volume.
    """
    out: list[SymbolHealthInput] = []
    for sym in symbols:
        has_live = sym in signals.turnover_24h
        baseline = Decimal(str(baselines.get(sym, 0.0))) if has_live else Decimal(0)
        out.append(
            SymbolHealthInput(
                symbol=sym,
                quote_volume_24h=signals.turnover_24h.get(sym, Decimal(0)),
                baseline_median_daily_quote_volume=baseline,
                trading_active=sym not in signals.inactive_symbols,
                stale_data=sym in signals.stale_symbols,
            )
        )
    return out


__all__ = ["LiveLiquiditySignals", "TurnoverProvider", "build_health_inputs", "fetch_live_signals"]
