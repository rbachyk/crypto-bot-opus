"""Alpha modules: regime gating, hard-gate rejections, deterministic setup_quality in [0, 1]."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.alpha import (
    CompressionBreakoutRanked,
    FailedBreakoutTrap,
    RelativeStrengthPullback,
)
from crypto_trading_bot.alpha.base import (
    ROUND_TRIP_COST_RATE,
    AlphaContext,
    expected_move_cost_multiple,
)
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime.router_v2 import ProductionRegime as R
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _bar(i: int, o: float, h: float, low: float, c: float) -> Kline:
    t = _T0 + timedelta(minutes=15 * i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m15,
        open_time=t, close_time=t + timedelta(minutes=15),
        open=D(str(o)), high=D(str(h)), low=D(str(low)), close=D(str(c)), volume=D("10"),
    )


def _legs_to_closes(legs: list[tuple[float, int]]) -> list[float]:
    closes = [legs[0][0]]
    for target, n in legs[1:]:
        start = closes[-1]
        for k in range(1, n + 1):
            closes.append(start + (target - start) * k / n)
    return closes


def _doji(i: int, c: float) -> Kline:  # clean doji => close-extrema are strict fractal pivots
    return _bar(i, c, c + 0.2, c - 0.2, c)


def _uptrend_pullback_candles() -> list[Kline]:
    # Rising confirmed pivots PH_a,PL1,PH1,PL2,PH2 (HH+HL = break of structure), a pull-back longer
    # than the micro-swing window, then a decision bar that turns UP with >= 2 confluences (micro
    # BOS up + strong close + momentum) - the §13.1 sequence, not a single bar over the prior bar.
    legs = [(100, 1), (110, 7), (102, 6), (117, 9), (106, 7), (126, 10), (120, 5)]
    out = [_doji(i, c) for i, c in enumerate(_legs_to_closes(legs))]
    out.append(_bar(len(out), 121.5, 123.5, 121.0, 123.5))  # D: bullish, closes at high, ~1.4 ATR
    return out


def _downtrend_pullback_candles() -> list[Kline]:
    # Exact mirror: falling pivots (LH+LL = break of structure down), a bounce, then a decision bar
    # that turns DOWN with >= 2 confluences (micro-BOS down + strong close + momentum).
    legs = [(100, 1), (90, 7), (98, 6), (83, 9), (94, 7), (74, 10), (80, 5)]
    out = [_doji(i, c) for i, c in enumerate(_legs_to_closes(legs))]
    out.append(_bar(len(out), 78.5, 79.0, 76.5, 76.5))  # D: bearish, closes at low
    return out


def _rs_ctx(
    direction: SignalType, regime: R, *, candles: list[Kline] | None = None
) -> AlphaContext:
    if candles is None:
        candles = (
            _uptrend_pullback_candles() if direction == SignalType.long
            else _downtrend_pullback_candles()
        )
    entry = candles[-1].close
    # Geometry is the module's own now; ctx stop/target are only placeholders.
    stop = entry * (D("0.98") if direction == SignalType.long else D("1.02"))
    target = entry * (D("1.1") if direction == SignalType.long else D("0.9"))
    return AlphaContext(
        symbol="X", active_regime=regime, regime_confidence=D("0.8"), direction=direction,
        entry=entry, stop=stop, target=target, candles=candles,
        relative_strength_rank_1h=D("0.8"), relative_strength_rank_4h=D("0.7"),
        volume_rank=D("0.7"),
    )


# --- RelativeStrengthPullback -----------------------------------------------


def test_rs_pullback_long_emits_only_in_trend_up() -> None:
    m = RelativeStrengthPullback()
    res = m.evaluate(_rs_ctx(SignalType.long, R.trend_up))
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "relative_strength_pullback"
    # A long in trend_down is not this module's setup.
    assert m.evaluate(_rs_ctx(SignalType.long, R.trend_down)) is None
    assert m.evaluate(_rs_ctx(SignalType.long, R.range)) is None


def test_rs_pullback_short_emits_only_in_trend_down() -> None:
    m = RelativeStrengthPullback()
    # A short in trend_up is not this module's setup.
    assert m.evaluate(_rs_ctx(SignalType.short, R.trend_up)) is None
    res = m.evaluate(_rs_ctx(SignalType.short, R.trend_down))
    assert res is not None and res.hard_gate_passed  # the mirror sequence passes on the down setup
    assert res.strategy_module == "relative_strength_pullback"


def test_rs_pullback_rejects_insufficient_setup_data() -> None:
    ctx = _rs_ctx(SignalType.long, R.trend_up)
    short_ctx = AlphaContext(
        symbol="X", active_regime=R.trend_up, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=ctx.entry, stop=ctx.stop, target=ctx.target,
        candles=ctx.candles[:5], relative_strength_rank_1h=D("0.8"),
        relative_strength_rank_4h=D("0.7"),
    )
    res = RelativeStrengthPullback().evaluate(short_ctx)
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "insufficient_setup_data"


def test_rs_pullback_setup_quality_is_deterministic_and_in_unit_interval() -> None:
    ctx = _rs_ctx(SignalType.long, R.trend_up)
    a = RelativeStrengthPullback().evaluate(ctx)
    b = RelativeStrengthPullback().evaluate(ctx)
    assert a is not None and b is not None
    assert a.setup_quality == b.setup_quality
    assert D("0") <= a.setup_quality <= D("1")


# --- CompressionBreakoutRanked ----------------------------------------------


def _breakout_candles() -> list[Kline]:
    out = [_bar(i, 100.0, 100.05, 99.95, 100.0) for i in range(30)]  # compressed
    out.append(_bar(30, 100.0, 103.1, 99.98, 103.0))  # strong-bodied breakout, closes at high
    return out


def test_compression_breakout_emits_only_in_breakout_expansion() -> None:
    m = CompressionBreakoutRanked()
    candles = _breakout_candles()
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.breakout_expansion, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=entry, stop=entry * D("0.98"),
        target=entry * D("1.06"), candles=candles, volume_rank=D("0.7"),
    )
    res = m.evaluate(ctx)
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "compression_breakout_ranked"
    assert m.evaluate(_dataclass_replace_regime(ctx, R.trend_up)) is None
    assert m.evaluate(_dataclass_replace_regime(ctx, R.range)) is None


def test_compression_breakout_rejects_strong_bar_that_stays_inside_donchian() -> None:
    # A strong-bodied bar that closes near its high but still INSIDE the 20-bar channel is not a
    # breakout (§13.2 Donchian gate) - the old implementation accepted it.
    candles = [_bar(i, 100.0, 100.8, 99.2, 100.0) for i in range(30)]  # channel ~99.2..100.8
    candles.append(_bar(30, 99.5, 100.6, 99.45, 100.55))  # strong body, but close 100.55 < 100.8
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.breakout_expansion, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=entry, stop=entry * D("0.98"),
        target=entry * D("1.08"), candles=candles, volume_rank=D("0.8"),
    )
    res = CompressionBreakoutRanked().evaluate(ctx)
    assert res is not None and res.rejection_reason == "close_inside_donchian"


# --- FailedBreakoutTrap ------------------------------------------------------


def _failed_breakdown_candles() -> list[Kline]:
    # A wide ~95.5..104.5 range (24 bars), then a real failed breakdown: a bar CLOSES below 95.5,
    # the next bar CLOSES back inside with a big lower (rejection) wick. Target = midpoint (100).
    out = [_bar(i, 100.0, 101.0, 99.0, 100.0) for i in range(25)]
    out[5] = _bar(5, 100.0, 104.5, 99.0, 100.0)    # range high
    out[15] = _bar(15, 100.0, 101.0, 95.5, 100.0)  # range low
    out.append(_bar(25, 96.0, 96.5, 94.5, 95.0))   # breakout: closes below the range low
    out.append(_bar(26, 96.0, 96.5, 94.5, 96.0))   # failure: closes back inside, deep lower wick
    return out


def test_failed_breakout_trap_emits_only_in_range() -> None:
    m = FailedBreakoutTrap()
    candles = _failed_breakdown_candles()
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.range, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=entry, stop=entry * D("0.985"),
        target=entry * D("1.03"), candles=candles,
    )
    res = m.evaluate(ctx)
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "failed_breakout_trap"
    assert res.tp_planned is not None and res.tp_planned > res.entry_planned  # fade up to the mean
    assert res.exit_policy is None  # mean reversion to a fixed midpoint target: HOLD, no trailing
    assert D("0") <= res.setup_quality <= D("1")
    assert m.evaluate(_dataclass_replace_regime(ctx, R.trend_up)) is None


def test_failed_breakout_trap_rejects_a_single_boundary_wick() -> None:
    # A bar that merely WICKS below the range but does not CLOSE outside first is not a failed
    # breakout (the old implementation fired on this; the new one must not).
    candles = _failed_breakdown_candles()
    candles[25] = _bar(25, 100.0, 100.5, 94.5, 100.0)  # wick below, but closes back at 100 (inside)
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.range, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=entry, stop=entry * D("0.985"),
        target=entry * D("1.03"), candles=candles,
    )
    res = FailedBreakoutTrap().evaluate(ctx)
    assert res is not None and res.rejection_reason == "no_failed_breakout"


def _dataclass_replace_regime(ctx: AlphaContext, regime: R) -> AlphaContext:
    from dataclasses import replace

    return replace(ctx, active_regime=regime)


# --- §13 cost-multiple gate (run f7c242 cost-wall fix) ----------------------


def test_expected_move_cost_multiple_is_move_over_round_trip_cost() -> None:
    # 1% target move on a 100 entry, against the ~17 bps round-trip cost.
    assert expected_move_cost_multiple(D("100"), D("101")) == D("0.01") / ROUND_TRIP_COST_RATE
    assert expected_move_cost_multiple(D("100"), None) == 0  # no target -> 0
    assert expected_move_cost_multiple(D("0"), D("101")) == 0  # bad entry -> 0




# --- §13.1 pullback structure + continuation-trigger hard gates --------------


def test_pullback_does_not_fire_mid_pullback() -> None:
    # The valid uptrend/pull-back structure, but the decision bar is still FALLING (a weak down bar,
    # no resumption). The entry must wait for the pull-back to demonstrably complete, not fire mid-
    # pull-back (point B), so it must NOT pass - either the depth is now out of band or the
    # completion confluences are absent.
    candles = _uptrend_pullback_candles()
    candles[-1] = _bar(len(candles) - 1, 120.0, 120.2, 118.5, 118.6)  # still pulling back; weak
    ctx = _rs_ctx(SignalType.long, R.trend_up, candles=candles)
    res = RelativeStrengthPullback().evaluate(ctx)
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason in {"pullback_not_confirmed", "pullback_out_of_band"}
