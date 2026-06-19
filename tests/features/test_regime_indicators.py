"""ADX/DMI + Choppiness/Donchian regime detectors: indicator math + classification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe
from crypto_trading_bot.features.regime import RegimeDetectorProtocol
from crypto_trading_bot.features.regime_indicators import (
    AdxRegimeDetector,
    ChoppinessRegimeDetector,
    adx_dmi,
    choppiness_index,
)

_T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _kl(closes: list[float], *, span: float = 0.004) -> list[Kline]:
    """Build candles from closes, with high/low a fixed fraction around the close."""
    out: list[Kline] = []
    for i, c in enumerate(closes):
        cd = Decimal(str(c))
        out.append(
            Kline(
                exchange=Exchange.bybit, symbol="ETHUSDT", timeframe=Timeframe.m5,
                open_time=_T0 + timedelta(minutes=5 * i),
                close_time=_T0 + timedelta(minutes=5 * (i + 1)),
                open=cd, high=cd * Decimal(str(1 + span)), low=cd * Decimal(str(1 - span)),
                close=cd, volume=Decimal("100"),
            )
        )
    return out


def _uptrend(n: int = 60, step: float = 0.01) -> list[float]:
    return [100.0 * (1 + step) ** i for i in range(n)]


def _range(n: int = 60) -> list[float]:
    return [100.0 + (2.0 if i % 2 == 0 else -2.0) for i in range(n)]


def test_adx_dmi_detects_a_clean_uptrend() -> None:
    closes = _uptrend()
    highs = [c * 1.004 for c in closes]
    lows = [c * 0.996 for c in closes]
    adx, plus_di, minus_di = adx_dmi(highs, lows, closes, period=14)
    assert adx > 25.0  # strong trend
    assert plus_di > minus_di  # up


def test_choppiness_low_in_trend_high_in_range() -> None:
    up = _uptrend()
    rng = _range()
    ci_trend = choppiness_index([c * 1.004 for c in up], [c * 0.996 for c in up], up, window=14)
    ci_range = choppiness_index([c * 1.004 for c in rng], [c * 0.996 for c in rng], rng, window=14)
    assert ci_trend < 38.2  # trending
    assert ci_range > ci_trend  # choppier than the trend


def test_detectors_satisfy_the_protocol_and_label_trend_up() -> None:
    for det in (AdxRegimeDetector(), ChoppinessRegimeDetector()):
        assert isinstance(det, RegimeDetectorProtocol)
        snap = det.classify(_kl(_uptrend()))
        assert snap.regime is MarketRegime.trend_up
        assert snap.is_tradeable is True


def test_detectors_no_trade_on_insufficient_history() -> None:
    snap = AdxRegimeDetector().classify(_kl(_uptrend(5)))
    assert snap.regime is MarketRegime.no_trade and snap.is_tradeable is False
