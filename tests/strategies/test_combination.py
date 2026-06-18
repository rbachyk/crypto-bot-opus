"""Regime-routed combination: routes to the right member per regime; no-trade regimes flat."""

from __future__ import annotations

from collections.abc import Sequence

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeConfig, RegimeSnapshot
from crypto_trading_bot.strategies.base import FLAT, Signal, SignalType, Strategy
from crypto_trading_bot.strategies.combination import (
    RegimeRoutedStrategy,
    StrategyMember,
    build_default_combination,
)


class _FixedRegime:
    """Fake detector that always returns ``regime`` (for routing tests)."""

    def __init__(self, regime: MarketRegime) -> None:
        self._regime = regime
        self.config = RegimeConfig()

    def classify(self, history: Sequence[Kline], **_: object) -> RegimeSnapshot:
        return RegimeSnapshot(
            symbol="X",
            timeframe="1h",
            timestamp=None,
            regime=self._regime,
            is_tradeable=self._regime.is_tradeable,
            reason_codes=[],
            features={},
        )


class _Tagged(Strategy):
    def __init__(self, tag: str) -> None:
        self.name = tag
        self._tag = tag

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        # A long entry tagged by rationale so the test can see which member fired.
        return Signal(SignalType.long, stop_loss=None, rationale=self._tag, take_profit=None)


def _combo(regime: MarketRegime) -> RegimeRoutedStrategy:
    members = [
        StrategyMember(_Tagged("trend"), frozenset({"trend_up", "trend_down"}), priority=20),
        StrategyMember(_Tagged("range"), frozenset({"range"}), priority=5),
    ]
    return RegimeRoutedStrategy(members, detector=_FixedRegime(regime))  # type: ignore[arg-type]


def _hist(n: int = 30) -> list[Kline]:
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from crypto_trading_bot.domain.market_data import Exchange, Timeframe

    return [
        Kline(
            exchange=Exchange.bybit,
            symbol="X",
            timeframe=Timeframe.h1,
            open_time=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(hours=i),
            close_time=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(hours=i + 1),
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
        )
        for i in range(n)
    ]


def test_routes_to_trend_member_in_trend_regime() -> None:
    sig = _combo(MarketRegime.trend_up).evaluate(_hist())
    assert sig.rationale == "trend"
    assert sig.regime == "trend_up"


def test_routes_to_range_member_in_range_regime() -> None:
    sig = _combo(MarketRegime.range).evaluate(_hist())
    assert sig.rationale == "range"


def test_no_trade_regime_is_flat() -> None:
    sig = _combo(MarketRegime.high_volatility_chop_no_trade).evaluate(_hist())
    assert sig.type == SignalType.flat
    assert any("no_trade_regime" in c for c in sig.reason_codes)


def test_no_eligible_member_is_flat() -> None:
    # Only a range member, but the regime is a trend → nothing eligible → flat.
    combo = RegimeRoutedStrategy(
        [StrategyMember(_Tagged("range"), frozenset({"range"}))],
        detector=_FixedRegime(MarketRegime.trend_up),  # type: ignore[arg-type]
    )
    sig = combo.evaluate(_hist())
    assert sig.type == SignalType.flat
    assert any("no_strategy_for_regime" in c for c in sig.reason_codes)


def test_insufficient_history_is_flat() -> None:
    combo = RegimeRoutedStrategy(
        [StrategyMember(_Tagged("t"), frozenset())],
        detector=_FixedRegime(MarketRegime.trend_up),  # type: ignore[arg-type]
    )
    assert combo.evaluate([]).type == SignalType.flat


def test_default_combination_has_three_families() -> None:
    combo = build_default_combination()
    names = {m.strategy.name for m in combo.members}
    assert names == {
        "regime_trend_continuation",
        "vol_expansion_breakout",
        "range_mean_reversion_vwap",
    }
    # Highest priority (trend continuation) is first after sorting.
    assert combo.members[0].strategy.name == "regime_trend_continuation"
    assert FLAT.type == SignalType.flat  # sanity
