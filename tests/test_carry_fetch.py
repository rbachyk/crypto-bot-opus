"""Paginated carry fetch helpers: multi-page funding/kline walks via mock transport."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from crypto_trading_bot.data.carry_fetch import fetch_all_funding, fetch_all_klines
from crypto_trading_bot.domain.market_data import MarketDataError, Timeframe
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData

_MIN_MS = 60_000


def _client(handler: object) -> BybitPublicMarketData:
    http = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return BybitPublicMarketData(http=http, allowed_symbols={"BTCUSDT"})


def test_fetch_all_funding_paginates_until_short_page() -> None:
    # Two pages: a full 200-row page then a short page → loop stops, rows de-duplicated.
    full = [
        {
            "symbol": "BTCUSDT",
            "fundingRate": "0.0001",
            "fundingRateTimestamp": str(i * 8 * 3600_000),
        }
        for i in range(1, 201)
    ]
    short = [{"symbol": "BTCUSDT", "fundingRate": "0.0002", "fundingRateTimestamp": "0"}]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = full if calls["n"] == 1 else short
        return httpx.Response(200, json={"retCode": 0, "result": {"list": body}})

    rates = fetch_all_funding(
        _client(handler),
        "BTCUSDT",
        start=datetime(1970, 1, 1, tzinfo=UTC),
        end=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert calls["n"] == 2  # one full page forced a second fetch; short page ended it
    assert len(rates) == 201  # 200 + 1 unique timestamps
    assert all(rates[i].funding_time <= rates[i + 1].funding_time for i in range(len(rates) - 1))


def test_fetch_all_klines_stops_on_empty_page() -> None:
    rows = [[str(i * _MIN_MS), "100", "101", "99", "100", "5", "500"] for i in range(1, 11)]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = rows if calls["n"] == 1 else []
        return httpx.Response(200, json={"retCode": 0, "result": {"list": body}})

    klines = fetch_all_klines(
        _client(handler),
        "BTCUSDT",
        Timeframe.m1,
        start=datetime(1970, 1, 1, tzinfo=UTC),
        end=datetime(2030, 1, 1, tzinfo=UTC),
    )
    # A short (<1000) first page ends the loop immediately.
    assert calls["n"] == 1
    assert len(klines) == 10


def test_rate_limit_is_retried_with_backoff() -> None:
    # First call hits the rate limit, second succeeds → one retry, then short page ends it.
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200, json={"retCode": 10006, "retMsg": "Too many visits.", "result": {}}
            )
        return httpx.Response(
            200,
            json={
                "retCode": 0,
                "result": {
                    "list": [
                        {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingRateTimestamp": "0"}
                    ]
                },
            },
        )

    slept: list[float] = []
    rates = fetch_all_funding(
        _client(handler),
        "BTCUSDT",
        start=datetime(1970, 1, 1, tzinfo=UTC),
        end=datetime(2030, 1, 1, tzinfo=UTC),
        sleep=slept.append,
    )
    assert calls["n"] == 2  # retried once after the rate-limit response
    assert slept and slept[0] > 0  # backed off before retrying
    assert len(rates) == 1


def test_non_rate_limit_error_is_not_retried() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"retCode": 10001, "retMsg": "bad symbol", "result": {}})

    with pytest.raises(MarketDataError):
        fetch_all_funding(
            _client(handler),
            "BTCUSDT",
            start=datetime(1970, 1, 1, tzinfo=UTC),
            end=datetime(2030, 1, 1, tzinfo=UTC),
            sleep=lambda _s: None,
        )
