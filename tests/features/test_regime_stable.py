"""Stable regime layer: confirmation hysteresis + volatility axis + jitter reduction."""

from __future__ import annotations

from collections.abc import Sequence

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeConfig, RegimeSnapshot
from crypto_trading_bot.features.regime_stable import (
    StableRegimeDetector,
    VolatilityState,
    classify_volatility_state,
)


class _ScriptedBase:
    """A fake base detector that returns a pre-scripted regime per call (for hysteresis tests)."""

    def __init__(self, regimes: list[MarketRegime]) -> None:
        self._regimes = list(regimes)
        self._i = 0
        self.config = RegimeConfig()

    def classify(
        self, history: Sequence[Kline], *, symbol: str | None = None, timeframe: str | None = None
    ) -> RegimeSnapshot:
        regime = self._regimes[min(self._i, len(self._regimes) - 1)]
        self._i += 1
        return RegimeSnapshot(
            symbol="ETHUSDT",
            timeframe="1h",
            timestamp=None,
            regime=regime,
            is_tradeable=regime.is_tradeable,
            reason_codes=[],
            features={"realized_vol": 0.005, "atr_pct": 0.005, "range_ratio": 1.0},
        )


def _labels(detector: StableRegimeDetector, n: int) -> list[MarketRegime]:
    return [detector.classify([]).regime for _ in range(n)]


# --- hysteresis --------------------------------------------------------------


def test_first_classification_is_adopted_immediately() -> None:
    det = StableRegimeDetector(_ScriptedBase([MarketRegime.trend_up]), confirm_bars=3)  # type: ignore[arg-type]
    assert det.classify([]).regime is MarketRegime.trend_up


def test_single_bar_flip_is_ignored() -> None:
    # trend_up, one bar of range, back to trend_up → the range blip must NOT switch the label.
    base = _ScriptedBase(
        [MarketRegime.trend_up, MarketRegime.range, MarketRegime.trend_up, MarketRegime.trend_up]
    )
    det = StableRegimeDetector(base, confirm_bars=3)  # type: ignore[arg-type]
    assert _labels(det, 4) == [MarketRegime.trend_up] * 4


def test_sustained_change_switches_after_confirm_bars() -> None:
    # trend_up then range x3 → switches to range exactly on the 3rd confirming bar.
    base = _ScriptedBase(
        [MarketRegime.trend_up, MarketRegime.range, MarketRegime.range, MarketRegime.range]
    )
    det = StableRegimeDetector(base, confirm_bars=3)  # type: ignore[arg-type]
    labels = _labels(det, 4)
    assert labels[0] is MarketRegime.trend_up
    assert labels[1] is MarketRegime.trend_up  # 1/3 confirmed
    assert labels[2] is MarketRegime.trend_up  # 2/3 confirmed
    assert labels[3] is MarketRegime.range  # 3/3 → switched


def test_alternating_noise_never_switches() -> None:
    base = _ScriptedBase([MarketRegime.trend_up, MarketRegime.range] * 10)
    det = StableRegimeDetector(base, confirm_bars=3)  # type: ignore[arg-type]
    assert set(_labels(det, 20)) == {MarketRegime.trend_up}  # candidate never confirms 3 in a row


def test_confirm_bars_one_means_no_hysteresis() -> None:
    base = _ScriptedBase([MarketRegime.trend_up, MarketRegime.range])
    det = StableRegimeDetector(base, confirm_bars=1)  # type: ignore[arg-type]
    assert _labels(det, 2) == [MarketRegime.trend_up, MarketRegime.range]


def test_is_transitioning_flag() -> None:
    base = _ScriptedBase([MarketRegime.trend_up, MarketRegime.range, MarketRegime.range])
    det = StableRegimeDetector(base, confirm_bars=3)  # type: ignore[arg-type]
    det.classify([])  # trend_up
    snap = det.classify([])  # raw=range, stable still trend_up, candidate 1/3
    assert snap.is_transitioning is True
    assert snap.raw_regime is MarketRegime.range and snap.regime is MarketRegime.trend_up
    assert snap.confirm_count == 1


# --- volatility axis ---------------------------------------------------------


def test_volatility_state_classification() -> None:
    cfg = RegimeConfig()
    assert classify_volatility_state({"realized_vol": 0.05}, cfg) is VolatilityState.high
    assert (
        classify_volatility_state({"realized_vol": 0.001, "range_ratio": 3.0}, cfg)
        is VolatilityState.expansion
    )
    assert (
        classify_volatility_state({"realized_vol": 0.001, "atr_pct": 0.0001}, cfg)
        is VolatilityState.compression
    )
    assert (
        classify_volatility_state(
            {"realized_vol": 0.005, "atr_pct": 0.005, "range_ratio": 1.0}, cfg
        )
        is VolatilityState.normal
    )


def test_snapshot_exposes_volatility_state() -> None:
    det = StableRegimeDetector(_ScriptedBase([MarketRegime.trend_up]), confirm_bars=2)  # type: ignore[arg-type]
    snap = det.classify([])
    assert isinstance(snap.volatility_state, VolatilityState)
    assert snap.to_dict()["volatility_state"] == str(snap.volatility_state)
