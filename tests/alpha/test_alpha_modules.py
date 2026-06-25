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


def test_rs_pullback_long_emits_in_trend_up_and_range_not_trend_down() -> None:
    m = RelativeStrengthPullback()
    res = m.evaluate(_rs_ctx(SignalType.long, R.trend_up))
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "relative_strength_pullback"
    # The up-structure (HH+HL) also fires in a (regime-mislabelled) range - its own gates decide.
    res_range = m.evaluate(_rs_ctx(SignalType.long, R.range))
    assert res_range is not None and res_range.hard_gate_passed
    # ...but a long is not this module's setup in a down-trend.
    assert m.evaluate(_rs_ctx(SignalType.long, R.trend_down)) is None


def test_rs_pullback_short_emits_only_in_trend_down() -> None:
    m = RelativeStrengthPullback()
    # A short in trend_up is not this module's setup.
    assert m.evaluate(_rs_ctx(SignalType.short, R.trend_up)) is None
    res = m.evaluate(_rs_ctx(SignalType.short, R.trend_down))
    assert res is not None and res.hard_gate_passed  # the mirror sequence passes on the down setup
    assert res.strategy_module == "relative_strength_pullback"


def test_rs_pullback_market_context_gate() -> None:
    from dataclasses import replace

    m = RelativeStrengthPullback()
    long_ctx = _rs_ctx(SignalType.long, R.range)    # up-structure fixture
    short_ctx = _rs_ctx(SignalType.short, R.range)  # down-structure fixture
    # Up backdrop: long trades, short is against the drift.
    assert m.evaluate(replace(long_ctx, htf_trend_dir=D("0.5"))).hard_gate_passed
    assert m.evaluate(replace(short_ctx, htf_trend_dir=D("0.5"))).rejection_reason == \
        "htf_trend_against"
    # Down backdrop: short trades, long is against the drift.
    assert m.evaluate(replace(short_ctx, htf_trend_dir=D("-0.5"))).hard_gate_passed
    assert m.evaluate(replace(long_ctx, htf_trend_dir=D("-0.5"))).rejection_reason == \
        "htf_trend_against"
    # Undecided (within the dead zone): neither side trades - range has its own strategies.
    assert m.evaluate(replace(long_ctx, htf_trend_dir=D("0.1"))).rejection_reason == \
        "htf_trend_undecided"
    # No context fed -> gate skipped (the up-structure long still passes).
    assert m.evaluate(replace(long_ctx, htf_trend_dir=None)).hard_gate_passed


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


def test_compression_breakout_emits_in_range_and_breakout_expansion() -> None:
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
    # The squeeze's natural regime: a compression breakout fires in `range` too (same setup).
    res_range = m.evaluate(_dataclass_replace_regime(ctx, R.range))
    assert res_range is not None and res_range.hard_gate_passed
    # ...but not in a trend regime - that is not this module's setup.
    assert m.evaluate(_dataclass_replace_regime(ctx, R.trend_up)) is None
    assert m.evaluate(_dataclass_replace_regime(ctx, R.trend_down)) is None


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


def _swept_support_candles() -> list[Kline]:
    # A tested range ~100..112 (resistance and support each touched >= 2x via pivots), then a
    # decision bar that SWEEPS below support (wick to 98.5, taking the stops) and RECLAIMS, closing
    # 101.5 with a big lower (rejection) wick and a strong close. Target = midpoint (~106).
    legs = [(106, 1), (112, 11), (100, 11), (112, 11), (100, 11), (112, 8), (101, 6)]
    out = [_doji(i, c) for i, c in enumerate(_legs_to_closes(legs))]
    out.append(_bar(len(out), 100.5, 102.0, 98.5, 101.5))
    return out


def _swept_resistance_candles() -> list[Kline]:
    # Mirror: a bar that SWEEPS above resistance (wick to 113.5) and reclaims down, closing 110.5.
    legs = [(106, 1), (112, 11), (100, 11), (112, 11), (100, 11), (112, 8), (111, 6)]
    out = [_doji(i, c) for i, c in enumerate(_legs_to_closes(legs))]
    out.append(_bar(len(out), 111.5, 113.5, 110.0, 110.5))
    return out


def test_failed_breakout_trap_emits_only_in_range() -> None:
    m = FailedBreakoutTrap()
    candles = _swept_support_candles()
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


def test_failed_breakout_trap_short_fades_a_swept_resistance() -> None:
    candles = _swept_resistance_candles()
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.range, regime_confidence=D("0.8"),
        direction=SignalType.short, entry=entry, stop=entry * D("1.015"),
        target=entry * D("0.97"), candles=candles,
    )
    res = FailedBreakoutTrap().evaluate(ctx)
    assert res is not None and res.hard_gate_passed
    assert res.tp_planned is not None and res.tp_planned < res.entry_planned  # fades down to mean


def test_failed_breakout_trap_rejects_without_a_sweep() -> None:
    # The tested range, but the decision bar stays INSIDE (no wick beyond support) -> nothing was
    # swept, so there is no failed break to fade.
    candles = _swept_support_candles()
    candles[-1] = _bar(len(candles) - 1, 101.0, 102.0, 100.5, 101.5)  # inside the range, no sweep
    entry = candles[-1].close
    ctx = AlphaContext(
        symbol="X", active_regime=R.range, regime_confidence=D("0.8"),
        direction=SignalType.long, entry=entry, stop=entry * D("0.985"),
        target=entry * D("1.03"), candles=candles,
    )
    res = FailedBreakoutTrap().evaluate(ctx)
    assert res is not None and res.rejection_reason == "no_sweep_reclaim"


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
