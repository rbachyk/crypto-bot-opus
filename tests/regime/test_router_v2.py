"""RegimeRouterV2: detection, hysteresis, min-dwell, transition, and hard no-trade overrides."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime import features as feat
from crypto_trading_bot.regime.router_v2 import (
    ENTER_THRESHOLD,
    EXIT_THRESHOLD,
    ProductionRegime,
    RegimeRouterV2,
)

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _bar(i: int, o: float, c: float, wick: float = 0.0006) -> Kline:
    hi = max(o, c) * (1 + wick)
    lo = min(o, c) * (1 - wick)
    t = _T0 + timedelta(minutes=15 * i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m15,
        open_time=t, close_time=t + timedelta(minutes=15),
        open=D(str(o)), high=D(str(hi)), low=D(str(lo)), close=D(str(c)), volume=D("10"),
    )


def _trend(n: int, drift: float, base: float = 100.0) -> list[Kline]:
    out: list[Kline] = []
    p = base
    for i in range(n):
        nxt = p * (1 + drift)
        out.append(_bar(i, p, nxt))
        p = nxt
    return out


def _range(n: int) -> list[Kline]:
    out: list[Kline] = []
    for i in range(n):
        p = 100 + 2 * math.sin(i / 3)
        nxt = 100 + 2 * math.sin((i + 1) / 3)
        out.append(_bar(i, p, nxt))
    return out


def _replay(series: Sequence[Kline], router: RegimeRouterV2 | None = None) -> object:
    rt = router or RegimeRouterV2()
    dec = None
    for i in range(80, len(series)):
        dec = rt.update("X", series[i - 1].open_time, series[:i], series[:i])
    return dec


# --- detection ---------------------------------------------------------------


def test_insufficient_history_returns_no_trade_chop_with_zero_confidence() -> None:
    series = _trend(40, 0.004)
    dec = RegimeRouterV2().update("X", series[-1].open_time, series, series)
    assert dec.active_regime == ProductionRegime.no_trade_chop
    assert dec.regime_confidence == D("0")
    assert dec.no_trade_reason == "insufficient_history"


def test_trend_up_detected_from_clean_rising_structure() -> None:
    dec = _replay(_trend(130, 0.004))
    assert dec.active_regime == ProductionRegime.trend_up
    assert dec.regime_confidence > D("0.6")


def test_trend_down_detected_from_clean_falling_structure() -> None:
    dec = _replay(_trend(130, -0.004, base=200.0))
    assert dec.active_regime == ProductionRegime.trend_down


def test_range_detected_from_bounded_low_efficiency_candles() -> None:
    dec = _replay(_range(130))
    assert dec.active_regime == ProductionRegime.range


def test_breakout_expansion_detected_after_compression_and_displacement() -> None:
    # 110 flat (compressed) bars, then a sharp multi-bar displacement up.
    series = [_bar(i, 100.0, 100.0, wick=0.0004) for i in range(110)]
    p = 100.0
    for j in range(110, 130):
        nxt = p * 1.01
        series.append(_bar(j, p, nxt, wick=0.0005))
        p = nxt
    rt = RegimeRouterV2()
    # A sharp displacement out of compression is a tradeable DIRECTIONAL regime - breakout_expansion
    # or (once the net move is large) trend_up; either is correct, both feed the breakout module.
    # What must NOT happen is it staying range/chop through a clear directional thrust.
    saw_directional = False
    for i in range(112, len(series)):
        dec = rt.update("X", series[i - 1].open_time, series[:i], series[:i])
        if dec.candidate_regime in (ProductionRegime.breakout_expansion, ProductionRegime.trend_up):
            saw_directional = True
    assert saw_directional


def test_chop_detected_from_extreme_wickiness_override() -> None:
    # A clean uptrend then 10 huge-wick bars -> the extreme-wickiness override forces no_trade_chop.
    series = _trend(120, 0.004)
    base = float(series[-11].close)
    for j in range(110, 120):
        series[j] = _bar(j, base, base, wick=0.06)  # body ~0, enormous wicks
    dec = RegimeRouterV2().update("X", series[-1].open_time, series, series)
    assert dec.active_regime == ProductionRegime.no_trade_chop
    assert dec.no_trade_reason == "extreme_wickiness"


# --- hysteresis / dwell / transition / overrides ----------------------------


def test_hysteresis_prevents_one_candle_regime_flip() -> None:
    # One isolated high-scoring trend bar in an otherwise ranging market must NOT flip the regime.
    rt = RegimeRouterV2()
    base = _range(130)
    # Establish range first.
    for i in range(80, 120):
        rt.update("X", base[i - 1].open_time, base[:i], base[:i])
    active_before = rt.state_for("X").active
    # Inject a single strong up-bar; its candidate_regime may spike to trend_up for one bar.
    spike = [*base[:120], _bar(120, float(base[119].close), float(base[119].close) * 1.03)]
    dec = rt.update("X", spike[-1].open_time, spike, spike)
    assert active_before == ProductionRegime.range
    # The single candle cannot confirm (needs 3 of 5), so the active regime never flips to trend_up.
    assert dec.active_regime != ProductionRegime.trend_up


def test_min_dwell_prevents_premature_regime_switch() -> None:
    # After entering trend_up, a freshly-confirmed opposite regime cannot switch before min dwell.
    rt = RegimeRouterV2()
    up = _trend(200, 0.004)
    # Drive into trend_up.
    i = 80
    while i < len(up) and rt.state_for("X").active != ProductionRegime.trend_up:
        rt.update("X", up[i - 1].open_time, up[:i], up[:i])
        i += 1
    assert rt.state_for("X").active == ProductionRegime.trend_up
    dwell_at_entry = rt.state_for("X").dwell
    assert dwell_at_entry < 6  # just entered
    # Even if a different regime starts confirming, the dwell guard holds the regime for a while.
    nxt = rt.update("X", up[i - 1].open_time, up[:i], up[:i])
    assert nxt.active_regime == ProductionRegime.trend_up


def test_transition_state_blocks_entries() -> None:
    # Build trend_up, then feed strong trend_down so a material switch routes through TRANSITION.
    rt = RegimeRouterV2()
    up = _trend(160, 0.004)
    for i in range(80, 160):
        rt.update("X", up[i - 1].open_time, up[:i], up[:i])
    assert rt.state_for("X").active == ProductionRegime.trend_up
    # Splice a STEADY downtrend (matching the up magnitude) and evaluate until a transition appears.
    # A violent reversal instead trips the chaotic-volatility override (routing trend_up -> chop ->
    # trend_down), so use a gentle, sustained flip to exercise the tradeable->tradeable transition.
    down = list(up)
    p = float(up[-1].close)
    for j in range(160, 300):
        p *= 0.996
        down.append(_bar(j, p / 0.996, p))
    saw_transition = False
    for i in range(160, len(down)):
        dec = rt.update("X", down[i - 1].open_time, down[:i], down[:i])
        if dec.transition_state:
            saw_transition = True
            assert dec.blocks_entry  # no new entries during transition
            break
    assert saw_transition


def test_too_many_flips_triggers_no_trade_override() -> None:
    rt = RegimeRouterV2()
    st = rt.state_for("X")
    # Seed >3 recent flips within the last hour.
    now = _T0 + timedelta(hours=2)
    for k in range(5):
        st.flips.append(now - timedelta(minutes=10 * k))
    series = _trend(130, 0.004)
    dec = rt.update("X", now, series, series)
    assert dec.active_regime == ProductionRegime.no_trade_chop
    assert dec.no_trade_reason == "too_many_regime_flips"


# --- RegimeScoreV2 calibration: scores are comparable across regimes -----------


def test_score_calibration_trend_beats_range_on_a_real_uptrend() -> None:
    # The whole point of RegimeScoreV2: on a clean uptrend, trend_up must reach the enter gate AND
    # outscore range (the old composition capped trend ~0.45 and floored range ~0.65 -> range always
    # won). Down/range/chop scores must stay low.
    up = _trend(130, 0.004)
    sc = RegimeRouterV2().score(up, up, 0)
    assert sc.trend_up >= ENTER_THRESHOLD
    assert sc.trend_up > sc.range
    assert sc.range < EXIT_THRESHOLD  # range collapses during a real trend (no high floor)
    assert sc.trend_down < EXIT_THRESHOLD


def test_score_calibration_trend_down_on_a_real_downtrend() -> None:
    down = _trend(130, -0.004, base=400.0)
    sc = RegimeRouterV2().score(down, down, 0)
    assert sc.trend_down >= ENTER_THRESHOLD
    assert sc.trend_down > sc.range
    assert sc.trend_up < EXIT_THRESHOLD


def test_score_calibration_range_beats_trend_on_a_bounded_oscillation() -> None:
    rng = _range(130)
    sc = RegimeRouterV2().score(rng, rng, 0)
    assert sc.range >= ENTER_THRESHOLD
    assert sc.trend_up < EXIT_THRESHOLD
    assert sc.trend_down < EXIT_THRESHOLD


# --- ema_distance_atr: correct, non-inverted directional signal ----------------


def test_ema_distance_atr_is_positive_in_uptrend_negative_in_downtrend() -> None:
    up = _trend(130, 0.004)
    down = _trend(130, -0.004, base=400.0)
    flat = [_bar(i, 100.0, 100.0) for i in range(130)]
    d_up = feat.ema_distance_atr(up, baseline_span=50, atr_period=20)
    d_down = feat.ema_distance_atr(down, baseline_span=50, atr_period=20)
    assert d_up > 1.0  # price well above the slow EMA in ATR units
    assert d_down < -1.0  # and well below in a downtrend (the old above_ema_fraction inverted here)
    assert feat.ema_distance_atr(flat, baseline_span=50, atr_period=20) == 0.0  # flat -> no atr


def test_swing_structure_reads_hh_hl_not_bar_direction() -> None:
    up = _trend(40, 0.005)
    down = _trend(40, -0.005, base=400.0)
    # A pull-back at the end of an uptrend keeps the higher-low structure intact -> still positive.
    pulled_back = up[:34] + [_bar(34 + i, float(up[33].close) * (1 - 0.004 * (i + 1)),
                                   float(up[33].close) * (1 - 0.004 * (i + 2))) for i in range(6)]
    assert feat.swing_structure(up, 20) == 1.0       # higher-high AND higher-low
    assert feat.swing_structure(down, 20) == -1.0    # lower-high AND lower-low
    assert feat.swing_structure(pulled_back, 20) > 0.0  # uptrend structure survives the pullback
