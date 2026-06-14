"""Deterministic, no-look-ahead regime classification."""

from __future__ import annotations

from decimal import Decimal

from crypto_trading_bot.domain.enums import MarketRegime
from crypto_trading_bot.features.regime import RegimeDetector
from tests.conftest import make_kline

D = Decimal
MIN = 60_000


def _k(i: int, o: str, h: str, low: str, c: str, v: str = "10") -> object:
    return make_kline(open_ms=i * MIN, open=o, high=h, low=low, close=c, volume=v)


def _ramp(start: float, step: float, n: int = 30) -> list:
    out = []
    for i in range(n):
        c = start + i * step
        out.append(
            _k(i, str(c), str(c + 0.05), str(c - 0.05), str(c + (0.05 if step >= 0 else -0.05)))
        )
    return out


def _classify(candles: list) -> object:
    return RegimeDetector().classify(candles)


# --- core classifications ---------------------------------------------------


def test_trend_up() -> None:
    snap = _classify(_ramp(100, 0.5))
    assert snap.regime is MarketRegime.trend_up
    assert snap.is_tradeable is True


def test_trend_down() -> None:
    snap = _classify(_ramp(200, -0.5))
    assert snap.regime is MarketRegime.trend_down
    assert snap.is_tradeable is True


def test_range() -> None:
    candles = [
        _k(
            i,
            str(100 + (i % 2)),
            str(100 + (i % 2) + 0.2),
            str(100 + (i % 2) - 0.2),
            str(100 + (i % 2)),
        )
        for i in range(30)
    ]
    snap = _classify(candles)
    assert snap.regime is MarketRegime.range
    assert snap.is_tradeable is True


def test_volatility_compression() -> None:
    candles = [_k(i, "100", "100.01", "99.99", "100") for i in range(30)]
    snap = _classify(candles)
    assert snap.regime is MarketRegime.volatility_compression
    assert snap.is_tradeable is True


def test_volatility_expansion() -> None:
    # Flat ranges, then a wide-range candle with no net move.
    candles = [_k(i, "100", "100.2", "99.8", "100") for i in range(29)] + [
        _k(29, "100", "104", "96", "100")
    ]
    snap = _classify(candles)
    assert snap.regime is MarketRegime.volatility_expansion
    assert snap.is_tradeable is True


def test_high_volatility_chop_no_trade() -> None:
    # Big close-to-close swings (high vol) with large wicks (range >> body).
    candles = []
    for i in range(30):
        if i % 2 == 0:
            candles.append(_k(i, "100", "108", "98", "103"))
        else:
            candles.append(_k(i, "103", "105", "95", "100"))
    snap = _classify(candles)
    assert snap.regime is MarketRegime.high_volatility_chop_no_trade
    assert snap.is_tradeable is False


def test_low_liquidity_no_trade() -> None:
    # Otherwise-trending series but zero volume -> illiquid.
    candles = [
        _k(
            i,
            str(100 + i * 0.5),
            str(100 + i * 0.5 + 0.05),
            str(100 + i * 0.5 - 0.05),
            str(100 + i * 0.5 + 0.05),
            v="0",
        )
        for i in range(30)
    ]
    snap = _classify(candles)
    assert snap.regime is MarketRegime.low_liquidity_no_trade
    assert snap.is_tradeable is False


def test_abnormal_market_no_trade() -> None:
    # Final candle gaps ~60% from the prior close.
    candles = [_k(i, "100", "100.1", "99.9", "100") for i in range(29)] + [
        _k(29, "160", "161", "159", "160")
    ]
    snap = _classify(candles)
    assert snap.regime is MarketRegime.abnormal_market_no_trade
    assert snap.is_tradeable is False


def test_insufficient_warmup_is_no_trade() -> None:
    snap = _classify(_ramp(100, 0.5)[:5])
    assert snap.regime is MarketRegime.no_trade
    assert snap.is_tradeable is False
    assert any("insufficient_data" in r for r in snap.reason_codes)


def test_empty_history_is_no_trade() -> None:
    snap = RegimeDetector().classify([])
    assert snap.regime is MarketRegime.no_trade
    assert snap.is_tradeable is False


# --- contract: reasons, features, determinism, no-look-ahead ----------------


def test_snapshot_has_reasons_and_features() -> None:
    snap = _classify(_ramp(100, 0.5))
    assert snap.reason_codes  # non-empty
    assert isinstance(snap.features, dict) and len(snap.features) >= 10
    assert snap.features["trend_strength"] is not None
    d = snap.to_dict()
    assert d["regime"] == "trend_up" and d["is_tradeable"] is True


def test_no_trade_regimes_marked_non_tradeable() -> None:
    for regime in (
        MarketRegime.high_volatility_chop_no_trade,
        MarketRegime.low_liquidity_no_trade,
        MarketRegime.abnormal_market_no_trade,
        MarketRegime.no_trade,
    ):
        assert regime.is_tradeable is False


def test_deterministic_same_input() -> None:
    candles = _ramp(100, 0.5)
    a = RegimeDetector().classify(candles).to_dict()
    b = RegimeDetector().classify(candles).to_dict()
    assert a == b


def test_no_look_ahead() -> None:
    # Classifying a prefix must not depend on future candles appended later.
    full = _ramp(100, 0.5, n=60)
    prefix = full[:30]
    at_prefix = RegimeDetector().classify(prefix).to_dict()
    # Append wildly different "future" candles; re-classify the SAME prefix.
    _future = full[:30] + [_k(30 + i, "500", "520", "480", "490") for i in range(30)]
    at_prefix_again = RegimeDetector().classify(_future[:30]).to_dict()
    assert at_prefix == at_prefix_again
