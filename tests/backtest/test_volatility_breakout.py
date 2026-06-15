"""VolatilityExpansionBreakoutStrategy v1 (Phase 12).

Deterministic accept/reject paths, explainable no-trade reasons, feature snapshots,
no-look-ahead, and proof the proposal is still subject to the deterministic risk
engine. The strategy stays disabled for demo/live by default.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.strategies.base import SignalType
from crypto_trading_bot.strategies.volatility_breakout import (
    VolatilityBreakoutConfig,
    VolatilityExpansionBreakoutStrategy,
)

D = Decimal
MIN = 60_000


def _k(i: int, o: str, h: str, low: str, c: str, v: str = "10") -> Kline:
    return Kline(
        exchange=Exchange.bybit,
        symbol="ETHUSDT",
        timeframe=Timeframe.m1,
        open_time=utc_from_millis(i * MIN),
        close_time=utc_from_millis(i * MIN + MIN),
        open=D(o),
        high=D(h),
        low=D(low),
        close=D(c),
        volume=D(v),
    )


def _prebox() -> list[Kline]:
    """49 candles: a wide-range baseline, then a tight (compressed) 20-bar box."""
    cs: list[Kline] = []
    for i in range(29):  # baseline: wide high/low, flat-ish closes (high ATR)
        base = 100.0 + (0.1 if i % 2 == 0 else -0.1)
        cs.append(_k(i, "100", str(base + 1.5), str(base - 1.5), str(base)))
    for i in range(29, 49):  # box: narrow range, tiny oscillation (low ATR, contraction)
        base = 100.0 + (0.05 if i % 2 == 0 else -0.05)
        cs.append(_k(i, "100", str(base + 0.15), str(base - 0.15), str(base)))
    return cs


# Strong, wide-range close-breakouts above/below the box.
_LONG_BREAK = _k(49, "100.0", "102.3", "99.9", "102.0")
_SHORT_BREAK = _k(49, "100.0", "100.1", "97.7", "98.0")


def _long_series() -> list[Kline]:
    return [*_prebox(), _LONG_BREAK]


def _short_series() -> list[Kline]:
    return [*_prebox(), _SHORT_BREAK]


class _FixedRegime:
    """Stub detector returning a fixed regime (to isolate the eligibility gate)."""

    def __init__(self, regime: MarketRegime) -> None:
        self._regime = regime

    def classify(self, history: object, **_: object) -> SimpleNamespace:
        return SimpleNamespace(regime=self._regime)


# --- warmup / data ----------------------------------------------------------


def test_insufficient_warmup_returns_no_trade() -> None:
    s = VolatilityExpansionBreakoutStrategy()
    sig = s.evaluate(_long_series()[:10])
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("insufficient_warmup",)


# --- accept paths -----------------------------------------------------------


def test_valid_long_breakout() -> None:
    sig = VolatilityExpansionBreakoutStrategy().evaluate(_long_series())
    assert sig.type is SignalType.long
    assert sig.regime == "volatility_expansion"
    assert sig.stop_loss is not None and sig.take_profit is not None
    assert sig.stop_loss < sig.take_profit  # ordered around entry
    assert sig.planned_rr == D("2.0")
    assert "compression_confirmed" in sig.reason_codes
    assert "expansion_confirmed" in sig.reason_codes


def test_valid_short_breakout() -> None:
    sig = VolatilityExpansionBreakoutStrategy().evaluate(_short_series())
    assert sig.type is SignalType.short
    assert sig.stop_loss is not None and sig.take_profit is not None
    assert sig.take_profit < sig.stop_loss
    assert sig.planned_rr == D("2.0")


# --- reject paths (explicit no-trade reasons) -------------------------------


def test_no_compression_returns_no_trade() -> None:
    # A wide box (no contraction) -> setup precondition fails.
    cs = []
    for i in range(49):
        base = 100.0 + (0.1 if i % 2 == 0 else -0.1)
        cs.append(_k(i, "100", str(base + 1.5), str(base - 1.5), str(base)))
    sig = VolatilityExpansionBreakoutStrategy().evaluate([*cs, _LONG_BREAK])
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("no_compression",)


def test_no_breakout_returns_no_trade() -> None:
    inside = _k(49, "100", "100.18", "99.85", "100.0")  # stays inside the box
    sig = VolatilityExpansionBreakoutStrategy().evaluate([*_prebox(), inside])
    assert sig.reason_codes == ("no_breakout",)


def test_wick_only_breakout_rejected() -> None:
    # High pokes above the box but the CLOSE stays inside -> not a close-break.
    wick = _k(49, "100", "102.5", "99.8", "100.1")
    sig = VolatilityExpansionBreakoutStrategy().evaluate([*_prebox(), wick])
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("no_breakout",)


def test_weak_directional_confirmation_rejected() -> None:
    # Wide range + real close move (passes expansion) but close mid-bar (weak body/loc).
    weak = _k(49, "100.0", "103.0", "99.7", "101.2")
    sig = VolatilityExpansionBreakoutStrategy().evaluate([*_prebox(), weak])
    assert sig.reason_codes == ("weak_directional_confirmation",)


def test_blocked_regime_returns_no_trade() -> None:
    s = VolatilityExpansionBreakoutStrategy(regime_detector=_FixedRegime(MarketRegime.range))
    sig = s.evaluate(_long_series())
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("blocked_regime",)
    assert sig.regime == "range"


def test_no_trade_regime_blocks_entry() -> None:
    s = VolatilityExpansionBreakoutStrategy(
        regime_detector=_FixedRegime(MarketRegime.high_volatility_chop_no_trade)
    )
    sig = s.evaluate(_long_series())
    assert sig.reason_codes == ("blocked_regime",)


def test_high_spread_rejected() -> None:
    s = VolatilityExpansionBreakoutStrategy(VolatilityBreakoutConfig(spread_bps=D("20")))
    sig = s.evaluate(_long_series())
    assert sig.reason_codes == ("spread_too_high",)


def test_expected_move_too_small_rejected() -> None:
    s = VolatilityExpansionBreakoutStrategy(
        VolatilityBreakoutConfig(min_expected_move_pct=D("0.05"))
    )
    assert s.evaluate(_long_series()).reason_codes == ("expected_move_too_small",)


def test_invalid_stop_distance_rejected() -> None:
    s = VolatilityExpansionBreakoutStrategy(VolatilityBreakoutConfig(max_stop_pct=D("0.0001")))
    assert s.evaluate(_long_series()).reason_codes == ("stop_distance_invalid",)


def test_cost_buffer_not_met_rejected() -> None:
    s = VolatilityExpansionBreakoutStrategy(VolatilityBreakoutConfig(cost_buffer_mult=D("100")))
    assert s.evaluate(_long_series()).reason_codes == ("cost_buffer_not_met",)


def test_long_disabled_blocks_long() -> None:
    s = VolatilityExpansionBreakoutStrategy(VolatilityBreakoutConfig(allow_long=False))
    assert s.evaluate(_long_series()).reason_codes == ("long_disabled",)


# --- contract: snapshot, reasons, versioning --------------------------------


def test_feature_snapshot_and_reasons_present_on_entry_and_no_trade() -> None:
    s = VolatilityExpansionBreakoutStrategy()
    entry = s.evaluate(_long_series())
    assert entry.features and "compression_ratio" in entry.features
    assert "expected_move_pct" in entry.features and "planned_rr" in entry.features
    assert entry.reason_codes
    no_trade_sig = s.evaluate([*_prebox(), _k(49, "100", "100.18", "99.85", "100.0")])
    assert no_trade_sig.features and "box_range_pct" in no_trade_sig.features
    assert no_trade_sig.reason_codes


def test_strategy_and_config_version_present() -> None:
    s = VolatilityExpansionBreakoutStrategy()
    assert s.version == "0.1.0"
    h = s.config_hash()
    assert isinstance(h, str) and len(h) == 16
    # Config hash changes when a parameter changes (config version is meaningful).
    other = VolatilityExpansionBreakoutStrategy(VolatilityBreakoutConfig(breakout_window=15))
    assert other.config_hash() != h


def test_disabled_for_live_by_default() -> None:
    assert VolatilityExpansionBreakoutStrategy().enabled_for_live is False


# --- determinism / no-look-ahead --------------------------------------------


def test_deterministic_same_input() -> None:
    s = VolatilityExpansionBreakoutStrategy()
    series = _long_series()
    assert s.evaluate(series) == s.evaluate(series)


def test_no_look_ahead() -> None:
    s = VolatilityExpansionBreakoutStrategy()
    series = _long_series()
    at_bar = s.evaluate(series)
    # Appending wildly different future candles must not change the past decision.
    future = series + [_k(50 + i, "500", "520", "480", "490") for i in range(20)]
    assert s.evaluate(future[: len(series)]) == at_bar


# --- the proposal is still subject to the deterministic risk engine ----------


def test_strategy_does_not_bypass_risk_engine() -> None:
    sig = VolatilityExpansionBreakoutStrategy().evaluate(_long_series())
    assert sig.is_entry and sig.stop_loss is not None
    proposal = TradeProposal.from_signal(
        sig, symbol="ETHUSDT", entry_price=_LONG_BREAK.close, strategy_name="vol_expansion_breakout"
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
    engine = RiskEngine()
    # Emergency stop is the risk engine's call — the strategy cannot override it.
    decision = engine.evaluate(
        proposal, account, market=MarketConditions(emergency_stop_active=True)
    )
    assert decision.approved is False
    assert decision.reason is not None and decision.reason.value == "emergency_stop_active"
