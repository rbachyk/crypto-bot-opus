"""RegimeTrendContinuationStrategy v1 (Phase 13).

Deterministic accept/reject paths, strict regime-derived side, explainable no-trade
reasons, feature snapshots, no-look-ahead, and proof the proposal is still subject to
the deterministic risk engine. The strategy stays disabled for demo/live by default.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from types import SimpleNamespace

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.strategies.base import SignalType
from crypto_trading_bot.strategies.trend_continuation import (
    RegimeTrendContinuationStrategy,
    TrendContinuationConfig,
)

D = Decimal
MIN = 60_000


def _k(i: int, o: float, h: float, low: float, c: float, v: str = "10") -> Kline:
    return Kline(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        timeframe=Timeframe.m1,
        open_time=utc_from_millis(i * MIN),
        close_time=utc_from_millis(i * MIN + MIN),
        open=D(str(o)),
        high=D(str(h)),
        low=D(str(low)),
        close=D(str(c)),
        volume=D(v),
    )


def _trend(direction: int, pullback: list[float], cont: Callable[[float], Kline]) -> list[Kline]:
    """44-bar trend leg → a `pullback` (against trend) → a continuation bar."""
    start = 100.0 if direction > 0 else 130.0
    step = 0.6 * direction
    cs: list[Kline] = []
    prev = start
    for i in range(44):
        c = start + i * step
        cs.append(_k(i, prev, max(prev, c) + 0.3, min(prev, c) - 0.3, c))
        prev = c
    for c in pullback:
        cs.append(_k(len(cs), prev, max(prev, c) + 0.15, min(prev, c) - 0.15, c))
        prev = c
    cs.append(cont(prev))
    return cs


_PB_LONG = [125.5, 125.2, 125.05, 124.95, 124.9]
_PB_SHORT = [104.5, 104.8, 104.95, 105.05, 105.1]
_CONT_UP = lambda p: _k(49, p, 126.15, p - 0.05, 126.0)  # noqa: E731
_CONT_DOWN = lambda p: _k(49, p, p + 0.05, 103.85, 104.0)  # noqa: E731


def _long_series() -> list[Kline]:
    return _trend(1, _PB_LONG, _CONT_UP)


def _short_series() -> list[Kline]:
    return _trend(-1, _PB_SHORT, _CONT_DOWN)


class _FixedRegime:
    """Stub detector returning a fixed regime (to isolate gates)."""

    def __init__(self, regime: MarketRegime) -> None:
        self._regime = regime

    def classify(self, history: object, **_: object) -> SimpleNamespace:
        return SimpleNamespace(regime=self._regime)


# --- warmup / data ----------------------------------------------------------


def test_insufficient_warmup_returns_no_trade() -> None:
    sig = RegimeTrendContinuationStrategy().evaluate(_long_series()[:10])
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("insufficient_warmup",)


def test_missing_required_data_returns_no_trade() -> None:
    # Perfectly flat candles -> ATR 0 -> cannot measure the setup.
    flat = [_k(i, 100, 100, 100, 100) for i in range(50)]
    assert RegimeTrendContinuationStrategy().evaluate(flat).reason_codes == (
        "missing_required_data",
    )


# --- accept paths -----------------------------------------------------------


def test_valid_long_continuation() -> None:
    sig = RegimeTrendContinuationStrategy().evaluate(_long_series())
    assert sig.type is SignalType.long
    assert sig.regime == "trend_up"
    assert sig.stop_loss is not None and sig.take_profit is not None
    assert sig.stop_loss < sig.take_profit
    assert sig.planned_rr == D("1.5")
    assert "trend_confirmed" in sig.reason_codes
    assert "continuation_confirmed" in sig.reason_codes
    assert sig.features["pullback_depth_atr_long"] is not None


def test_valid_short_continuation() -> None:
    sig = RegimeTrendContinuationStrategy().evaluate(_short_series())
    assert sig.type is SignalType.short
    assert sig.regime == "trend_down"
    assert sig.take_profit is not None and sig.stop_loss is not None
    assert sig.take_profit < sig.stop_loss
    assert sig.planned_rr == D("1.5")


# --- strict regime-derived side --------------------------------------------


def test_trend_up_never_produces_short() -> None:
    assert RegimeTrendContinuationStrategy().evaluate(_long_series()).type is not SignalType.short


def test_trend_down_never_produces_long() -> None:
    assert RegimeTrendContinuationStrategy().evaluate(_short_series()).type is not SignalType.long


def test_wrong_side_for_regime_when_required_side_disabled() -> None:
    s = RegimeTrendContinuationStrategy(TrendContinuationConfig(allow_long=False))
    assert s.evaluate(_long_series()).reason_codes == ("wrong_side_for_regime",)


# --- regime gating ----------------------------------------------------------


def test_blocked_regime_returns_no_trade() -> None:
    s = RegimeTrendContinuationStrategy(regime_detector=_FixedRegime(MarketRegime.range))
    sig = s.evaluate(_long_series())
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("blocked_regime",)
    assert sig.regime == "range"


def test_high_volatility_chop_regime_rejected() -> None:
    s = RegimeTrendContinuationStrategy(
        regime_detector=_FixedRegime(MarketRegime.high_volatility_chop_no_trade)
    )
    assert s.evaluate(_long_series()).reason_codes == ("high_volatility_chop",)


def test_trend_not_confirmed_returns_no_trade() -> None:
    # Regime forced to trend_up, but a flat series gives no positive slope.
    flat = [_k(i, 100, 100.3, 99.7, 100) for i in range(50)]
    s = RegimeTrendContinuationStrategy(regime_detector=_FixedRegime(MarketRegime.trend_up))
    assert s.evaluate(flat).reason_codes == ("trend_not_confirmed",)


# --- pullback / continuation paths -----------------------------------------


def test_pullback_too_shallow_returns_no_trade() -> None:
    # Clean uninterrupted uptrend: no real retracement.
    cs: list[Kline] = []
    prev = 100.0
    for i in range(50):
        c = 100.0 + i * 0.6
        cs.append(_k(i, prev, max(prev, c) + 0.05, min(prev, c) - 0.05, c))
        prev = c
    assert RegimeTrendContinuationStrategy().evaluate(cs).reason_codes == ("pullback_too_shallow",)


def test_pullback_too_deep_returns_no_trade() -> None:
    deep = _trend(1, [125.0, 124.2, 123.6, 123.3, 123.2], _CONT_UP)
    assert RegimeTrendContinuationStrategy().evaluate(deep).reason_codes == ("pullback_too_deep",)


def test_continuation_not_confirmed_returns_no_trade() -> None:
    # Valid pullback, but the final bar is a (normal-range) down bar — no trigger.
    weak = _trend(1, _PB_LONG, lambda p: _k(49, p, p + 0.3, p - 0.3, p - 0.25))
    assert RegimeTrendContinuationStrategy().evaluate(weak).reason_codes == (
        "continuation_not_confirmed",
    )


# --- execution / cost filter ------------------------------------------------


def test_high_spread_rejected() -> None:
    s = RegimeTrendContinuationStrategy(TrendContinuationConfig(spread_bps=D("20")))
    assert s.evaluate(_long_series()).reason_codes == ("spread_too_high",)


def test_expected_move_too_small_rejected() -> None:
    s = RegimeTrendContinuationStrategy(
        TrendContinuationConfig(min_expected_move_pct=D("0.05"))
    )
    assert s.evaluate(_long_series()).reason_codes == ("expected_move_too_small",)


def test_invalid_stop_distance_rejected() -> None:
    s = RegimeTrendContinuationStrategy(TrendContinuationConfig(max_stop_pct=D("0.0001")))
    assert s.evaluate(_long_series()).reason_codes == ("stop_distance_invalid",)


def test_cost_buffer_not_met_rejected() -> None:
    s = RegimeTrendContinuationStrategy(TrendContinuationConfig(cost_buffer_mult=D("100")))
    assert s.evaluate(_long_series()).reason_codes == ("cost_buffer_not_met",)


# --- contract: snapshot, reasons, versioning --------------------------------


def test_feature_snapshot_and_reasons_present() -> None:
    s = RegimeTrendContinuationStrategy()
    entry = s.evaluate(_long_series())
    assert entry.features and "trend_slope_mid" in entry.features
    assert "pullback_depth_atr_long" in entry.features and "planned_rr" in entry.features
    assert entry.reason_codes
    no_trade_sig = s.evaluate(_long_series()[:10])
    assert no_trade_sig.reason_codes  # explicit no-trade reason, never silent


def test_strategy_and_config_version_present() -> None:
    s = RegimeTrendContinuationStrategy()
    assert s.version == "0.1.0"
    h = s.config_hash()
    assert isinstance(h, str) and len(h) == 16
    other = RegimeTrendContinuationStrategy(TrendContinuationConfig(swing_lookback=15))
    assert other.config_hash() != h


def test_disabled_for_live_by_default() -> None:
    assert RegimeTrendContinuationStrategy().enabled_for_live is False


# --- determinism / no-look-ahead --------------------------------------------


def test_deterministic_same_input() -> None:
    s = RegimeTrendContinuationStrategy()
    series = _long_series()
    assert s.evaluate(series) == s.evaluate(series)


def test_no_look_ahead() -> None:
    s = RegimeTrendContinuationStrategy()
    series = _long_series()
    at_bar = s.evaluate(series)
    future = series + [_k(50 + i, 500, 520, 480, 490) for i in range(20)]
    assert s.evaluate(future[: len(series)]) == at_bar


# --- the proposal is still subject to the deterministic risk engine ----------


def test_strategy_does_not_bypass_risk_engine() -> None:
    sig = RegimeTrendContinuationStrategy().evaluate(_long_series())
    assert sig.is_entry and sig.stop_loss is not None
    proposal = TradeProposal.from_signal(
        sig,
        symbol="ETHUSDT",
        entry_price=D("126.0"),
        strategy_name="regime_trend_continuation",
    )
    account = AccountState(
        equity=D("100"),
        available_balance=D("100"),
        realized_pnl_today=D("0"),
        realized_pnl_week=D("0"),
        day_start_equity=D("100"),
        week_start_equity=D("100"),
        peak_equity=D("100"),
        consecutive_losses=0,
        open_positions=0,
    )
    decision = RiskEngine().evaluate(
        proposal, account, market=MarketConditions(emergency_stop_active=True)
    )
    assert decision.approved is False
    assert decision.reason is not None and decision.reason.value == "emergency_stop_active"
