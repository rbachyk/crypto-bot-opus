"""R8 experimental modules 4-5: contract, regime gating, reason codes, deterministic setup_quality.

These two modules are implemented to contract but kept OUT of ``PRODUCTION_MODULES`` (funding/OI
coverage + a separate walk-forward gate for module 4; market-shock context wiring for module 5).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_trading_bot.alpha import (
    EXPERIMENTAL_MODULES,
    PRODUCTION_MODULES,
    FundingOISqueezeContinuation,
    MarketShockRelativeStrength,
)
from crypto_trading_bot.alpha.base import AlphaContext, AlphaModule
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.regime.router_v2 import ProductionRegime as R
from crypto_trading_bot.strategies.base import SignalType

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _bar(i: int, o: float, c: float) -> Kline:
    hi, lo = max(o, c) * 1.001, min(o, c) * 0.999
    t = _T0 + timedelta(minutes=15 * i)
    return Kline(
        exchange=Exchange.bybit, symbol="X", timeframe=Timeframe.m15,
        open_time=t, close_time=t + timedelta(minutes=15),
        open=D(str(o)), high=D(str(hi)), low=D(str(lo)), close=D(str(c)), volume=D("10"),
    )


def _candles(n: int = 35) -> list[Kline]:
    out, p = [], 100.0
    for i in range(n):
        nxt = p * 1.003
        out.append(_bar(i, p, nxt))
        p = nxt
    return out


def _geom(direction: SignalType, entry: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """(entry, stop, target) with a planned RR of 2.0."""
    if direction == SignalType.long:
        stop = entry * D("0.98")
        return entry, stop, entry + 2 * (entry - stop)
    stop = entry * D("1.02")
    return entry, stop, entry - 2 * (stop - entry)


def _ctx(direction: SignalType, regime: R, **overrides: object) -> AlphaContext:
    candles = _candles()
    entry, stop, target = _geom(direction, candles[-1].close)
    base: dict[str, object] = dict(
        symbol="X", active_regime=regime, regime_confidence=D("0.8"), direction=direction,
        entry=entry, stop=stop, target=target, candles=candles,
    )
    base.update(overrides)
    return AlphaContext(**base)  # type: ignore[arg-type]


# --- FundingOISqueezeContinuation (module 4) --------------------------------


def _squeeze_long(**overrides: object) -> AlphaContext:
    # A valid long squeeze: shorts crowded (funding < 0), funding extreme, OI rising.
    defaults: dict[str, object] = dict(
        has_funding=True, has_open_interest=True,
        funding_zscore_30d=D("-2.0"), funding_sign=-1, oi_change_1h=D("0.05"),
    )
    defaults.update(overrides)
    return _ctx(SignalType.long, R.trend_up, **defaults)


def test_funding_squeeze_returns_none_outside_allowed_regimes() -> None:
    m = FundingOISqueezeContinuation()
    assert m.evaluate(_squeeze_long(active_regime=R.range)) is None
    assert m.evaluate(_squeeze_long(active_regime=R.no_trade_chop)) is None


def test_funding_squeeze_rejects_when_funding_absent() -> None:
    res = FundingOISqueezeContinuation().evaluate(_squeeze_long(has_funding=False))
    assert res is not None and not res.hard_gate_passed
    assert res.rejection_reason == "missing_funding_data"


def test_funding_squeeze_rejects_when_open_interest_absent() -> None:
    res = FundingOISqueezeContinuation().evaluate(_squeeze_long(has_open_interest=False))
    assert res is not None and res.rejection_reason == "missing_open_interest_data"


def test_funding_squeeze_rejects_when_funding_not_extreme() -> None:
    res = FundingOISqueezeContinuation().evaluate(_squeeze_long(funding_zscore_30d=D("-0.5")))
    assert res is not None and res.rejection_reason == "funding_not_extreme"


def test_funding_squeeze_rejects_when_funding_sign_is_with_the_trade() -> None:
    # Long with shorts NOT crowded (positive funding) is not a squeeze setup.
    res = FundingOISqueezeContinuation().evaluate(
        _squeeze_long(funding_zscore_30d=D("2.0"), funding_sign=1)
    )
    assert res is not None and res.rejection_reason == "funding_sign_not_squeeze"


def test_funding_squeeze_rejects_when_oi_not_rising() -> None:
    res = FundingOISqueezeContinuation().evaluate(_squeeze_long(oi_change_1h=D("0")))
    assert res is not None and res.rejection_reason == "open_interest_not_rising"


def test_funding_squeeze_passes_and_scores_deterministically() -> None:
    m = FundingOISqueezeContinuation()
    res = m.evaluate(_squeeze_long())
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "funding_oi_squeeze_continuation"
    assert D("0") <= res.setup_quality <= D("1")
    assert m.evaluate(_squeeze_long()).setup_quality == res.setup_quality  # deterministic


def test_funding_squeeze_short_uses_opposite_funding_sign() -> None:
    res = FundingOISqueezeContinuation().evaluate(
        _ctx(SignalType.short, R.trend_down, has_funding=True, has_open_interest=True,
             funding_zscore_30d=D("2.0"), funding_sign=1, oi_change_1h=D("0.05"))
    )
    assert res is not None and res.hard_gate_passed


# --- MarketShockRelativeStrength (module 5) ---------------------------------


def _shock_long(**overrides: object) -> AlphaContext:
    defaults: dict[str, object] = dict(
        market_shock_active=True, universe_breadth_stable=True,
        return_vs_universe_median=D("0.03"), reclaimed_vwap=True, holds_higher_low=True,
    )
    defaults.update(overrides)
    return _ctx(SignalType.long, R.trend_up, **defaults)


def test_market_shock_rejects_without_a_shock() -> None:
    res = MarketShockRelativeStrength().evaluate(_shock_long(market_shock_active=False))
    assert res is not None and res.rejection_reason == "no_market_shock"


def test_market_shock_rejects_when_breadth_not_stable() -> None:
    res = MarketShockRelativeStrength().evaluate(_shock_long(universe_breadth_stable=False))
    assert res is not None and res.rejection_reason == "breadth_not_stabilized"


def test_market_shock_long_rejects_when_it_did_not_outperform() -> None:
    res = MarketShockRelativeStrength().evaluate(_shock_long(return_vs_universe_median=D("-0.01")))
    assert res is not None and res.rejection_reason == "did_not_outperform_universe"


def test_market_shock_long_rejects_without_vwap_reclaim() -> None:
    res = MarketShockRelativeStrength().evaluate(_shock_long(reclaimed_vwap=False))
    assert res is not None and res.rejection_reason == "no_vwap_reclaim"


def test_market_shock_long_passes_and_scores_in_unit_range() -> None:
    m = MarketShockRelativeStrength()
    res = m.evaluate(_shock_long())
    assert res is not None and res.hard_gate_passed
    assert res.strategy_module == "market_shock_relative_strength"
    assert D("0") <= res.setup_quality <= D("1")
    assert m.evaluate(_shock_long()).setup_quality == res.setup_quality  # deterministic


def test_market_shock_short_wants_failed_reclaim_and_relative_weakness() -> None:
    res = MarketShockRelativeStrength().evaluate(
        _ctx(SignalType.short, R.trend_down, market_shock_active=True,
             universe_breadth_stable=True, return_vs_universe_median=D("-0.03"),
             reclaimed_vwap=False, holds_higher_low=False)
    )
    assert res is not None and res.hard_gate_passed


def test_market_shock_returns_none_in_no_trade_chop() -> None:
    res = MarketShockRelativeStrength().evaluate(_shock_long(active_regime=R.no_trade_chop))
    assert res is None


# --- packaging: experimental, never production ------------------------------


def test_experimental_modules_are_not_in_production() -> None:
    production_names = {m.name for m in PRODUCTION_MODULES}
    experimental_names = {m.name for m in EXPERIMENTAL_MODULES}
    assert experimental_names == {
        "funding_oi_squeeze_continuation", "market_shock_relative_strength",
    }
    assert production_names.isdisjoint(experimental_names)
    assert len(PRODUCTION_MODULES) == 3  # exactly the three production-research modules


def test_experimental_modules_satisfy_the_alpha_contract() -> None:
    for module in EXPERIMENTAL_MODULES:
        assert isinstance(module, AlphaModule)  # runtime_checkable Protocol
        assert module.allowed_regimes  # declares the regimes it trades
