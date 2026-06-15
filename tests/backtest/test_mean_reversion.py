"""RangeMeanReversionVWAPStrategy v1 (Phase 15) — disabled-by-default challenger.

Deterministic accept/reject paths, strict range-only eligibility, explainable no-trade
reasons, feature snapshots, no-look-ahead, no averaging-down/grid logic, registration as
a demo/live-disabled challenger, and proof the proposal is still risk-gated.
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from types import SimpleNamespace

from crypto_trading_bot.domain.enums import MarketRegime, TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.strategies import mean_reversion as mr_module
from crypto_trading_bot.strategies.base import SignalType
from crypto_trading_bot.strategies.mean_reversion import (
    RangeMeanReversionConfig,
    RangeMeanReversionVWAPStrategy,
)
from crypto_trading_bot.strategies.registry import ValidationStatus, build_default_registry
from crypto_trading_bot.strategies.router import StrategyRouter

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


def _base_range(n: int = 34, amp: float = 0.4) -> list[Kline]:
    """A tight, directionless oscillation around 100 (a `range` regime)."""
    cs: list[Kline] = []
    for i in range(n):
        off = amp if i % 2 == 0 else -amp
        o = 100.0 + off * 0.3
        c = 100.0 + off
        cs.append(_k(i, o, max(o, c) + 0.15, min(o, c) - 0.15, c))
    return cs


# Long: a failed downside continuation (hammer) that pokes below recent support and
# closes strong in the upper part of its bar, still below VWAP. Short: the mirror.
def _long_series() -> list[Kline]:
    return [*_base_range(), _k(34, 99.25, 99.4, 98.9, 99.3)]


def _short_series() -> list[Kline]:
    return [*_base_range(), _k(34, 100.75, 101.1, 100.6, 100.7)]


class _FixedRegime:
    def __init__(self, regime: MarketRegime) -> None:
        self._regime = regime

    def classify(self, history: object, **_: object) -> SimpleNamespace:
        return SimpleNamespace(regime=self._regime)


def _ranged(config: RangeMeanReversionConfig | None = None) -> RangeMeanReversionVWAPStrategy:
    """Strategy whose regime is forced to `range` (to isolate post-regime gates)."""
    return RangeMeanReversionVWAPStrategy(config, regime_detector=_FixedRegime(MarketRegime.range))


# --- warmup / data ----------------------------------------------------------


def test_insufficient_warmup_returns_no_trade() -> None:
    sig = RangeMeanReversionVWAPStrategy().evaluate(_long_series()[:10])
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("insufficient_warmup",)


def test_missing_required_data_returns_no_trade() -> None:
    flat = [_k(i, 100, 100, 100, 100) for i in range(34)]
    assert RangeMeanReversionVWAPStrategy().evaluate(flat).reason_codes == (
        "missing_required_data",
    )


def test_vwap_fallback_to_rolling_mean_is_explicit() -> None:
    # Zero volume -> VWAP falls back to a rolling mean; the fallback is flagged, not silent.
    zero_vol = [_k(i, c.open, c.high, c.low, c.close, v="0") for i, c in enumerate(_long_series())]
    sig = _ranged().evaluate(zero_vol)
    assert sig.features["vwap_available"] == 0.0
    assert sig.features["vwap"] is not None and sig.features["vwap"] > 0


# --- accept paths (real regime detector) ------------------------------------


def test_valid_range_long_mean_reversion() -> None:
    sig = RangeMeanReversionVWAPStrategy().evaluate(_long_series())
    assert sig.type is SignalType.long
    assert sig.regime == "range"
    assert sig.stop_loss is not None and sig.take_profit is not None
    assert sig.stop_loss < sig.take_profit  # stop below entry, target (VWAP) above
    assert sig.planned_rr is not None and sig.planned_rr > 0
    assert "failed_continuation_confirmed" in sig.reason_codes


def test_valid_range_short_mean_reversion() -> None:
    sig = RangeMeanReversionVWAPStrategy().evaluate(_short_series())
    assert sig.type is SignalType.short
    assert sig.regime == "range"
    assert sig.take_profit is not None and sig.stop_loss is not None
    assert sig.take_profit < sig.stop_loss


# --- strict regime eligibility ----------------------------------------------


def test_trend_up_blocks_mean_reversion() -> None:
    s = RangeMeanReversionVWAPStrategy(regime_detector=_FixedRegime(MarketRegime.trend_up))
    sig = s.evaluate(_short_series())  # price high, but trend_up forbids a short
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("trend_regime_blocked",)


def test_trend_down_blocks_mean_reversion() -> None:
    s = RangeMeanReversionVWAPStrategy(regime_detector=_FixedRegime(MarketRegime.trend_down))
    sig = s.evaluate(_long_series())  # price low, but trend_down forbids a long
    assert sig.type is SignalType.flat
    assert sig.reason_codes == ("trend_regime_blocked",)


def test_volatility_expansion_blocks_mean_reversion() -> None:
    s = RangeMeanReversionVWAPStrategy(
        regime_detector=_FixedRegime(MarketRegime.volatility_expansion)
    )
    assert s.evaluate(_long_series()).reason_codes == ("volatility_expansion_blocked",)


def test_no_trade_and_other_regimes_blocked() -> None:
    for regime in (
        MarketRegime.no_trade,
        MarketRegime.volatility_compression,
        MarketRegime.low_liquidity_no_trade,
        MarketRegime.abnormal_market_no_trade,
    ):
        s = RangeMeanReversionVWAPStrategy(regime_detector=_FixedRegime(regime))
        assert s.evaluate(_long_series()).reason_codes == ("blocked_regime",)


# --- post-regime reject gates (range forced) --------------------------------


def test_deviation_too_small_returns_no_trade() -> None:
    near_mean = [*_base_range(), _k(34, 99.98, 100.12, 99.92, 100.02)]
    assert _ranged().evaluate(near_mean).reason_codes == ("deviation_too_small",)


def test_failed_reversal_not_confirmed_returns_no_trade() -> None:
    # Stretched below, but the bar keeps falling (no rejection wick / weak close).
    no_reject = [*_base_range(), _k(34, 99.4, 99.45, 98.9, 98.95)]
    assert RangeMeanReversionVWAPStrategy().evaluate(no_reject).reason_codes == (
        "failed_reversal_not_confirmed",
    )


def test_trend_strength_too_high_returns_no_trade() -> None:
    trending = [
        _k(i, 100 + i * 0.3, 100 + i * 0.3 + 0.2, 100 + i * 0.3 - 0.2, 100 + i * 0.3)
        for i in range(34)
    ]
    trending.append(_k(34, 109.9, 110.0, 109.4, 109.5))
    assert _ranged().evaluate(trending).reason_codes == ("trend_strength_too_high",)


def test_high_spread_rejected() -> None:
    assert _ranged(RangeMeanReversionConfig(spread_bps=D("20"))).evaluate(
        _long_series()
    ).reason_codes == ("spread_too_high",)


def test_expected_move_too_small_rejected() -> None:
    assert _ranged(RangeMeanReversionConfig(min_expected_move_pct=D("0.05"))).evaluate(
        _long_series()
    ).reason_codes == ("expected_move_too_small",)


def test_invalid_stop_distance_rejected() -> None:
    assert _ranged(RangeMeanReversionConfig(max_stop_pct=D("0.0001"))).evaluate(
        _long_series()
    ).reason_codes == ("stop_distance_invalid",)


def test_cost_buffer_not_met_rejected() -> None:
    assert _ranged(RangeMeanReversionConfig(cost_buffer_mult=D("100"))).evaluate(
        _long_series()
    ).reason_codes == ("cost_buffer_not_met",)


def test_risk_reward_invalid_rejected() -> None:
    assert _ranged(RangeMeanReversionConfig(min_rr=D("100"))).evaluate(
        _long_series()
    ).reason_codes == ("risk_reward_invalid",)


# --- contract: snapshot, reasons, versioning --------------------------------


def test_feature_snapshot_and_reasons_present() -> None:
    sig = RangeMeanReversionVWAPStrategy().evaluate(_long_series())
    assert sig.features and "vwap" in sig.features and "stretch_atr" in sig.features
    assert sig.features["deviation"] is not None and sig.features["zscore"] is not None
    assert sig.reason_codes


def test_strategy_and_config_version_present() -> None:
    s = RangeMeanReversionVWAPStrategy()
    assert s.version == "0.1.0"
    h = s.config_hash()
    assert isinstance(h, str) and len(h) == 16
    other = RangeMeanReversionVWAPStrategy(RangeMeanReversionConfig(vwap_window=15))
    assert other.config_hash() != h


def test_disabled_for_live_by_default() -> None:
    assert RangeMeanReversionVWAPStrategy().enabled_for_live is False


# --- no averaging down / martingale / grid (constitutional) -----------------


def test_no_averaging_down_or_grid_logic() -> None:
    src = inspect.getsource(mr_module).lower()
    for banned in ("average_down", "averaging", "martingale", "grid", "add_to_position", "pyramid"):
        # The only permitted mentions are in the docstring's explicit prohibitions.
        assert f"def {banned}" not in src
    # Stateless: a fresh strategy holds no position/lot memory between calls.
    s = RangeMeanReversionVWAPStrategy()
    assert not any(
        hasattr(s, attr) for attr in ("position", "entries", "lots", "last_entry", "avg_price")
    )


def test_evaluate_returns_at_most_one_proposal() -> None:
    # Two calls on the same setup yield independent single proposals (no accumulation).
    s = RangeMeanReversionVWAPStrategy()
    a = s.evaluate(_long_series())
    b = s.evaluate(_long_series())
    assert a == b and a.is_entry


# --- determinism / no-look-ahead --------------------------------------------


def test_deterministic_same_input() -> None:
    s = RangeMeanReversionVWAPStrategy()
    series = _long_series()
    assert s.evaluate(series) == s.evaluate(series)


def test_no_look_ahead() -> None:
    s = RangeMeanReversionVWAPStrategy()
    series = _long_series()
    at_bar = s.evaluate(series)
    future = series + [_k(35 + i, 200, 220, 180, 190) for i in range(20)]
    assert s.evaluate(future[: len(series)]) == at_bar


# --- registry / router: disabled-by-default challenger ----------------------


def test_registered_as_backtest_only_challenger() -> None:
    entry = build_default_registry().get("range_mean_reversion_vwap")
    assert entry is not None
    assert entry.is_challenger is True
    assert entry.validation_status is ValidationStatus.backtest_only
    assert entry.strategy.enabled_for_live is False
    assert entry.allowed_regimes == frozenset({"range"})


def test_router_rejects_in_demo_and_mainnet_by_default() -> None:
    router = StrategyRouter(build_default_registry())
    for mode in (TradingMode.bybit_demo, TradingMode.live_mainnet):
        d = router.select(regime="range", symbol="ETHUSDT", trading_mode=mode)
        rejected = {r.name: r.reason for r in d.rejected}
        assert rejected["range_mean_reversion_vwap"] == "mode_not_approved"
        assert d.chosen_strategy != "range_mean_reversion_vwap"


def test_router_can_consider_it_only_in_backtest_range() -> None:
    router = StrategyRouter(build_default_registry())
    d = router.select(regime="range", symbol="ETHUSDT", trading_mode=TradingMode.backtest)
    # In range + backtest the mean-reversion challenger is eligible (regime-agnostic
    # baseline also is; priority chooses the baseline, but the challenger is NOT rejected).
    assert "range_mean_reversion_vwap" in d.eligible_strategies


# --- proposal still subject to the risk engine ------------------------------


def test_strategy_does_not_bypass_risk_engine() -> None:
    sig = RangeMeanReversionVWAPStrategy().evaluate(_long_series())
    assert sig.is_entry and sig.stop_loss is not None
    proposal = TradeProposal.from_signal(
        sig, symbol="ETHUSDT", entry_price=D("99.3"), strategy_name="range_mean_reversion_vwap"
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
