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


def _pullback_candles() -> list[Kline]:
    # 34 rising bars, then a final ~1 ATR pull-back that closes strong (reclaim).
    out: list[Kline] = []
    p = 100.0
    for i in range(34):
        nxt = p * 1.004
        out.append(_bar(i, p, nxt * 1.0006, p * 0.9994, nxt))
        p = nxt
    swing_high = max(float(c.high) for c in out[-20:])
    atr = sum(float(c.high) - float(c.low) for c in out[-14:]) / 14
    entry = swing_high - 1.0 * atr
    out.append(_bar(34, p, p * 1.0004, entry - 0.2 * atr, entry))  # dip + reclaim
    return out


def _rs_ctx(direction: SignalType, regime: R, *, rr: str = "3") -> AlphaContext:
    candles = _pullback_candles()
    entry = candles[-1].close
    if direction == SignalType.long:
        stop, target = entry * D("0.98"), entry * (D("1") + D("0.02") * D(rr))
    else:
        stop, target = entry * D("1.02"), entry * (D("1") - D("0.02") * D(rr))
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
    # Build a falling-pullback context: reuse helper but flip regime/direction is not symmetric,
    # so just assert the gating: short only considered in trend_down.
    assert m.evaluate(_rs_ctx(SignalType.short, R.trend_up)) is None
    res = m.evaluate(_rs_ctx(SignalType.short, R.trend_down))
    assert res is not None  # evaluated (may pass or fail gates), but it WAS our setup


def test_rs_pullback_rejects_rr_below_threshold() -> None:
    res = RelativeStrengthPullback().evaluate(_rs_ctx(SignalType.long, R.trend_up, rr="0.5"))
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "rr_below_threshold"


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


# --- FailedBreakoutTrap ------------------------------------------------------


def _failed_breakdown_candles() -> list[Kline]:
    out = [_bar(i, 100.0, 100.5, 99.5, 100.0) for i in range(20)]  # range 99.5..100.5
    # Last bar pokes below the range low (99.5) then closes back inside, near its high (reclaim).
    out.append(_bar(20, 99.6, 100.2, 99.0, 100.1))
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
    assert D("0") <= res.setup_quality <= D("1")
    assert m.evaluate(_dataclass_replace_regime(ctx, R.trend_up)) is None


def _dataclass_replace_regime(ctx: AlphaContext, regime: R) -> AlphaContext:
    from dataclasses import replace

    return replace(ctx, active_regime=regime)


# --- §13 cost-multiple gate (run f7c242 cost-wall fix) ----------------------


def test_expected_move_cost_multiple_is_move_over_round_trip_cost() -> None:
    # 1% target move on a 100 entry, against the ~17 bps round-trip cost.
    assert expected_move_cost_multiple(D("100"), D("101")) == D("0.01") / ROUND_TRIP_COST_RATE
    assert expected_move_cost_multiple(D("100"), None) == 0  # no target -> 0
    assert expected_move_cost_multiple(D("0"), D("101")) == 0  # bad entry -> 0


def _tiny_move_ctx(direction: SignalType, regime: R) -> AlphaContext:
    """Valid-geometry context whose RR is ~2 but whose absolute move is far below the cost wall."""
    candles = _pullback_candles()
    entry = candles[-1].close
    if direction == SignalType.long:
        stop, target = entry * D("0.9999"), entry * D("1.0002")  # ~0.02% move, rr ~2
    else:
        stop, target = entry * D("1.0001"), entry * D("0.9998")
    return AlphaContext(
        symbol="X", active_regime=regime, regime_confidence=D("0.8"), direction=direction,
        entry=entry, stop=stop, target=target, candles=candles,
        relative_strength_rank_1h=D("0.8"), relative_strength_rank_4h=D("0.7"),
        volume_rank=D("0.8"),
    )


def test_pullback_rejects_below_cost_multiple() -> None:
    res = RelativeStrengthPullback().evaluate(_tiny_move_ctx(SignalType.long, R.trend_up))
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "expected_move_below_cost_multiple"


def test_compression_rejects_below_cost_multiple() -> None:
    ctx = _tiny_move_ctx(SignalType.long, R.breakout_expansion)
    res = CompressionBreakoutRanked().evaluate(ctx)
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "expected_move_below_cost_multiple"


def test_failed_breakout_trap_rejects_below_cost_multiple() -> None:
    res = FailedBreakoutTrap().evaluate(_tiny_move_ctx(SignalType.long, R.range))
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "expected_move_below_cost_multiple"
