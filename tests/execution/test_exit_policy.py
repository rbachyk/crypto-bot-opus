"""Trade-management exit policy: fee-adjusted breakeven + R-trailing, no-lookahead, default off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.execution.exit_policy import NO_MANAGEMENT, ExitPolicy
from crypto_trading_bot.ml.candidate_dataset import simulate_candidate_outcome
from crypto_trading_bot.signals.candidates import CandidateSignal, ScoreComponents
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _bar(i: int, o: float, h: float, low: float, c: float) -> Kline:
    t = _T0 + timedelta(minutes=i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m1,
        open_time=t, close_time=t + timedelta(minutes=1),
        open=D(str(o)), high=D(str(h)), low=D(str(low)), close=D(str(c)), volume=D("1"),
    )


def _long(stop: str = "98", tp: str = "120") -> CandidateSignal:
    return CandidateSignal(
        candidate_id="c", timestamp=_T0, symbol="X", strategy_module="m",
        direction=SignalType.long, entry_reference_price=D("100"), stop_loss=D(stop),
        take_profit=D(tp), planned_rr=D("10"), risk_distance_pct=D("0.02"),
        rules_score=D("0.6"), components=ScoreComponents(),
    )


# --- managed_stop unit behaviour --------------------------------------------


def test_breakeven_is_entry_plus_fees_for_a_long() -> None:
    p = ExitPolicy(breakeven_trigger_r=D("1"), round_trip_cost_rate=D("0.0017"))
    # Not triggered below +1R favourable -> stop unchanged.
    assert p.managed_stop(side=PositionSide.long, entry_ref=D("100"), risk_per_unit=D("2"),
                          original_stop=D("98"), high_water=D("101")) == D("98")
    # Triggered at +1R (high_water 102) -> stop moves to entry + round-trip cost (100*1.0017).
    s = p.managed_stop(side=PositionSide.long, entry_ref=D("100"), risk_per_unit=D("2"),
                       original_stop=D("98"), high_water=D("102"))
    assert s == D("100") * D("1.0017")  # breakeven covers fees, not the bare entry


def test_breakeven_is_entry_minus_fees_for_a_short() -> None:
    p = ExitPolicy(breakeven_trigger_r=D("1"), round_trip_cost_rate=D("0.0017"))
    s = p.managed_stop(side=PositionSide.short, entry_ref=D("100"), risk_per_unit=D("2"),
                       original_stop=D("102"), high_water=D("98"))  # +1R favourable (down)
    assert s == D("100") * D("0.9983")


def test_trail_follows_high_water_and_only_tightens() -> None:
    p = ExitPolicy(trail_trigger_r=D("2"), trail_distance_r=D("1"))
    # +3R favourable (high_water 106, risk 2) -> trail = 106 - 1*2 = 104.
    s = p.managed_stop(side=PositionSide.long, entry_ref=D("100"), risk_per_unit=D("2"),
                       original_stop=D("98"), high_water=D("106"))
    assert s == D("104")
    # A lower original stop never loosens the trail back down.
    assert s >= D("98")


# --- end-to-end through the simulator ---------------------------------------


def test_breakeven_saves_a_trade_that_went_favorable_then_reversed() -> None:
    # Long from 100, stop 98 (risk 2). Price runs to 104 (+2R) then collapses to 90.
    fwd = [_bar(0, 100, 100, 100, 100), _bar(1, 100, 104, 100, 104), _bar(2, 103, 103, 90, 92)]
    no_mgmt = simulate_candidate_outcome(_long(), fwd)
    managed = simulate_candidate_outcome(
        _long(), fwd, exit_policy=ExitPolicy(breakeven_trigger_r=D("1"))
    )
    assert no_mgmt is not None and managed is not None
    assert no_mgmt.realized_R < D("-0.9")  # unmanaged: full stop loss
    assert managed.realized_R > no_mgmt.realized_R  # breakeven stop exits near 0, not -1R
    assert managed.realized_R > D("-0.2")


def test_default_simulation_is_unchanged_without_a_policy() -> None:
    fwd = [_bar(0, 100, 100, 100, 100), _bar(1, 100, 104, 100, 104), _bar(2, 103, 103, 90, 92)]
    a = simulate_candidate_outcome(_long(), fwd)
    b = simulate_candidate_outcome(_long(), fwd, exit_policy=NO_MANAGEMENT)
    assert a is not None and b is not None and a.realized_R == b.realized_R


def test_trailing_is_no_lookahead_same_bar_spike_and_drop_does_not_protect() -> None:
    # A single bar both spikes up (would raise the trail) AND craters (would hit it). Because the
    # high-water updates only AFTER the bar's exit check, that bar cannot protect itself -> the
    # original stop governs and the trade takes the loss (conservative).
    fwd = [_bar(0, 100, 100, 100, 100), _bar(1, 100, 110, 97, 97)]
    managed = simulate_candidate_outcome(
        _long(), fwd, exit_policy=ExitPolicy(trail_trigger_r=D("1"), trail_distance_r=D("1"))
    )
    assert managed is not None
    assert managed.realized_R < D("-0.9")  # the spike on the same bar did not save it
