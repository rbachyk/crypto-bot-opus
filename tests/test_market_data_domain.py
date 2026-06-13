"""Domain-level market data: Kline validation, timeframe/symbol parsing."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from crypto_trading_bot.domain.market_data import (
    Exchange,
    InvalidSymbolError,
    InvalidTimeframeError,
    Kline,
    Timeframe,
    ensure_utc,
    utc_from_millis,
    validate_symbol,
)
from tests.conftest import make_kline


def test_timeframe_metadata() -> None:
    assert Timeframe.m1.milliseconds == 60_000
    assert Timeframe.h1.seconds == 3600
    assert Timeframe.m15.bybit_interval == "15"
    assert Timeframe.from_string("5m") is Timeframe.m5
    assert Timeframe.from_bybit_interval("60") is Timeframe.h1


def test_invalid_timeframe_rejected() -> None:
    with pytest.raises(InvalidTimeframeError):
        Timeframe.from_string("2m")
    with pytest.raises(InvalidTimeframeError):
        Timeframe.from_bybit_interval("999")


def test_validate_symbol_normalizes_and_rejects() -> None:
    assert validate_symbol("ethusdt") == "ETHUSDT"
    with pytest.raises(InvalidSymbolError):
        validate_symbol("")
    with pytest.raises(InvalidSymbolError):
        validate_symbol("ETH/USDT")
    with pytest.raises(InvalidSymbolError):
        validate_symbol("BTCUSDT", allowed={"ETHUSDT"})


def test_ensure_utc_rejects_naive() -> None:
    with pytest.raises(ValueError):
        ensure_utc(datetime(2026, 6, 1, 0, 0, 0))
    aware = datetime(2026, 6, 1, tzinfo=UTC)
    assert ensure_utc(aware) == aware


def test_kline_is_validated_and_utc() -> None:
    kline = make_kline(open_ms=1_717_200_000_000)
    assert kline.open_time.tzinfo is not None
    assert kline.close_time == utc_from_millis(1_717_200_000_000 + 60_000)
    assert kline.natural_key == ("bybit", "ETHUSDT", "1m", kline.open_time)


def test_kline_rejects_inconsistent_ohlc() -> None:
    # high below the open/close is invalid.
    with pytest.raises(ValueError):
        Kline(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            timeframe=Timeframe.m1,
            open_time=utc_from_millis(0),
            close_time=utc_from_millis(60_000),
            open=Decimal("2500"),
            high=Decimal("2400"),  # < open
            low=Decimal("2300"),
            close=Decimal("2350"),
            volume=Decimal("1"),
        )


def test_kline_rejects_negative_volume() -> None:
    with pytest.raises(ValueError):
        make_kline(open_ms=0, volume="-1")


def test_kline_rejects_naive_timestamps() -> None:
    with pytest.raises(ValueError):
        Kline(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            timeframe=Timeframe.m1,
            open_time=datetime(2026, 6, 1),
            close_time=datetime(2026, 6, 1),
            open=Decimal("1"),
            high=Decimal("1"),
            low=Decimal("1"),
            close=Decimal("1"),
            volume=Decimal("0"),
        )
