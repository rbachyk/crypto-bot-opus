"""Bybit public adapter: payload mapping, ordering, no-credentials, validation."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from crypto_trading_bot.domain.market_data import (
    InvalidSymbolError,
    InvalidTimeframeError,
    MarketDataError,
    Timeframe,
)
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData, map_bybit_kline_row

# Bybit returns newest-first rows: [startMs, open, high, low, close, volume, turnover]
_SAMPLE_ROWS = [
    ["1717200060000", "2500.10", "2501.00", "2499.50", "2500.80", "10.5", "26250.0"],
    ["1717200000000", "2499.00", "2500.50", "2498.00", "2500.10", "12.0", "30000.0"],
]


def _mock_client(handler: object) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


def test_map_row_to_kline() -> None:
    kline = map_bybit_kline_row(_SAMPLE_ROWS[1], symbol="ETHUSDT", timeframe=Timeframe.m1)
    assert kline.open == Decimal("2499.00")
    assert kline.close == Decimal("2500.10")
    assert kline.turnover == Decimal("30000.0")
    assert kline.source == {"provider": "bybit", "category": None, "interval": "1"}
    # close_time is exactly one interval after open_time.
    assert (kline.close_time - kline.open_time).total_seconds() == 60


def test_fetch_klines_maps_and_sorts_ascending() -> None:
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        payload = {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"category": "linear", "symbol": "ETHUSDT", "list": _SAMPLE_ROWS},
        }
        return httpx.Response(200, json=payload)

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    klines = adapter.fetch_klines("ETHUSDT", "1m")

    assert len(klines) == 2
    # Ascending by open_time regardless of Bybit's newest-first ordering.
    assert klines[0].open_time < klines[1].open_time
    assert klines[0].open == Decimal("2499.00")
    assert all(k.symbol == "ETHUSDT" for k in klines)
    assert all(k.source is not None and k.source["category"] == "linear" for k in klines)


def test_public_market_data_requires_no_credentials() -> None:
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, json={"retCode": 0, "result": {"list": _SAMPLE_ROWS}})

    # Construct with no settings, env, or keys whatsoever.
    adapter = BybitPublicMarketData(http=_mock_client(handler))
    adapter.fetch_klines("ETHUSDT", "1m")

    # No auth/signature headers are ever attached for public data.
    for forbidden in ("authorization", "x-bapi-api-key", "x-bapi-sign", "api-key"):
        assert forbidden not in seen_headers


def test_bybit_error_payload_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"retCode": 10001, "retMsg": "bad", "result": {}})

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    with pytest.raises(Exception, match="Bybit API error"):
        adapter.fetch_klines("ETHUSDT", "1m")


def test_invalid_symbol_rejected_before_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("HTTP must not be called for an invalid symbol")

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    with pytest.raises(InvalidSymbolError):
        adapter.fetch_klines("BTCUSDT", "1m")  # not in default allow-set {ETHUSDT}
    with pytest.raises(InvalidSymbolError):
        adapter.fetch_klines("bad symbol", "1m")


def test_invalid_timeframe_rejected_before_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("HTTP must not be called for an invalid timeframe")

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    with pytest.raises(InvalidTimeframeError):
        adapter.fetch_klines("ETHUSDT", "2m")


# Bybit funding history rows (newest-first): {fundingRate, fundingRateTimestamp}
_SAMPLE_FUNDING = [
    {"symbol": "ETHUSDT", "fundingRate": "0.0001", "fundingRateTimestamp": "1717228800000"},
    {"symbol": "ETHUSDT", "fundingRate": "-0.00005", "fundingRateTimestamp": "1717200000000"},
]


def test_fetch_funding_history_maps_and_sorts_ascending() -> None:
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"retCode": 0, "result": {"list": _SAMPLE_FUNDING}})

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    rates = adapter.fetch_funding_history("ETHUSDT")

    assert len(rates) == 2
    # Ascending by funding_time despite Bybit's newest-first ordering.
    assert rates[0].funding_time < rates[1].funding_time
    assert rates[0].rate == Decimal("-0.00005")
    assert rates[1].rate == Decimal("0.0001")
    assert all(r.interval_hours == 8 for r in rates)
    assert all(r.symbol == "ETHUSDT" for r in rates)
    # Public funding endpoint hit; no auth headers required.
    req = captured["request"]
    assert "/v5/market/funding/history" in str(req.url)
    assert "authorization" not in {k.lower() for k in req.headers}


def test_fetch_funding_history_error_payload_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"retCode": 10001, "retMsg": "bad", "result": {}})

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    with pytest.raises(MarketDataError):
        adapter.fetch_funding_history("ETHUSDT")


def test_fetch_funding_history_invalid_symbol_rejected_before_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("HTTP must not be called for an invalid symbol")

    adapter = BybitPublicMarketData(http=_mock_client(handler))
    with pytest.raises(InvalidSymbolError):
        adapter.fetch_funding_history("BTCUSDT")
