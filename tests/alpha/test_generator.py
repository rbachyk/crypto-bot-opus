"""Canonical alpha candidate generator (P2J): real long/short geometry + true module names."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.alpha import PRODUCTION_MODULES
from crypto_trading_bot.alpha.generator import (
    GenerationInputs,
    directions_for_regime,
    generate,
    geometry,
)
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime.router_v2 import ProductionRegime
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _series(n: int, drift: float) -> list[Kline]:
    out: list[Kline] = []
    p = 100.0
    for i in range(n):
        nxt = p * (1 + drift)
        t = _T0 + timedelta(minutes=i)
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol="BTCUSDT", timeframe=Timeframe.m5,
                open_time=t, close_time=t + timedelta(minutes=5),
                open=D(str(round(p, 4))), high=D(str(round(max(p, nxt) * 1.001, 4))),
                low=D(str(round(min(p, nxt) * 0.999, 4))), close=D(str(round(nxt, 4))),
                volume=D("10"), turnover=D("1000"),
            )
        )
        p = nxt
    return out


def test_directions_by_regime() -> None:
    up = _series(5, 0.001)
    assert directions_for_regime(ProductionRegime.trend_up, up) == [SignalType.long]
    assert directions_for_regime(ProductionRegime.trend_down, up) == [SignalType.short]
    assert directions_for_regime(ProductionRegime.range, up) == [SignalType.long, SignalType.short]
    assert directions_for_regime(ProductionRegime.no_trade_chop, up) == []
    # Breakout direction follows the breakout bar's body.
    assert directions_for_regime(ProductionRegime.breakout_expansion, up) == [SignalType.long]


def test_geometry_long_and_short_are_well_formed() -> None:
    candles = _series(40, 0.001)
    atr = D("1")
    g_long = geometry(SignalType.long, candles, atr)
    assert g_long is not None
    entry, stop, tp = g_long
    assert stop < entry < tp  # long: stop below, target above
    g_short = geometry(SignalType.short, candles, atr)
    assert g_short is not None
    entry, stop, tp = g_short
    assert tp < entry < stop  # short: target below, stop above


def test_geometry_targets_4r_and_floors_the_stop_at_min_atr() -> None:
    # A near-flat series has a tiny swing, so the ATR floor governs the stop distance (EXIT-2).
    candles = _series(40, 0.0)
    atr = D("1")
    g = geometry(SignalType.long, candles, atr)
    assert g is not None
    entry, stop, tp = g
    risk = entry - stop
    assert risk >= D("1.5") * atr  # stop is at least 1.5 ATR away (not a hair-tight swing)
    assert tp - entry == D("4") * risk  # 4R take-profit cap


def test_generate_produces_real_module_names_not_always_long() -> None:
    gi = GenerationInputs(
        symbol="BTCUSDT", active_regime=ProductionRegime.trend_down,
        regime_confidence=D("0.8"), blocks_entry=False, candles=_series(40, -0.002),
        rs_rank_1h=D("0.2"), rs_rank_4h=D("0.3"), volume_rank=D("0.7"),
    )
    results = generate(PRODUCTION_MODULES, gi)
    assert results  # the trend module engages
    assert all(r.strategy_module != "always_long" for r in results)
    assert all(r.strategy_module == "relative_strength_pullback" for r in results)
    assert all(r.direction == SignalType.short for r in results)


def test_generate_long_in_trend_up() -> None:
    gi = GenerationInputs(
        symbol="BTCUSDT", active_regime=ProductionRegime.trend_up,
        regime_confidence=D("0.8"), blocks_entry=False, candles=_series(40, 0.002),
        rs_rank_1h=D("0.9"), rs_rank_4h=D("0.8"), volume_rank=D("0.7"),
    )
    results = generate(PRODUCTION_MODULES, gi)
    assert results and all(r.direction == SignalType.long for r in results)
    assert all(r.strategy_module == "relative_strength_pullback" for r in results)


def test_generate_empty_in_no_trade_and_when_blocked() -> None:
    candles = _series(40, 0.0)
    assert generate(PRODUCTION_MODULES, GenerationInputs(
        "BTCUSDT", ProductionRegime.no_trade_chop, D("0.5"), False, candles)) == []
    # A blocking regime (transition / no-trade override) generates nothing even if tradeable.
    assert generate(PRODUCTION_MODULES, GenerationInputs(
        "BTCUSDT", ProductionRegime.trend_up, D("0.5"), True, candles)) == []


def test_generator_imports_no_private_bybit_client() -> None:
    from pathlib import Path

    import crypto_trading_bot.alpha.generator as gen

    src = Path(gen.__file__).read_text()  # type: ignore[arg-type]
    assert "BybitDemoExecutionClient" not in src
    assert "BybitPrivateWebSocket" not in src
    assert "exchange.bybit" not in src
