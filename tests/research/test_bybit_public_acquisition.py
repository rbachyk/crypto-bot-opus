"""Real public Bybit acquisition client: instrument pagination + 24h-volume-ranked selection.

These exercise the only research module that speaks HTTP to Bybit, via httpx.MockTransport (no
network). The critical regression: instruments-info carries no volume, so without merging the
tickers endpoint selection would rank every symbol at volume 0 and degrade to alphabetical order.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research._bybit_public import BybitPublicAcquisitionClient

pytestmark = pytest.mark.unit
_MIN_MS = 60_000


def _instrument(symbol: str) -> dict[str, object]:
    return {
        "symbol": symbol, "status": "Trading", "baseCoin": symbol[:-4],
        "quoteCoin": "USDT", "launchTime": "1600000000000",
    }


def _client(handler: object) -> BybitPublicAcquisitionClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return BybitPublicAcquisitionClient(http=http)


def test_lists_paginated_instruments_with_24h_quote_volume() -> None:
    # instruments-info returns two pages; tickers carries the volume the selector ranks by.
    page1 = [_instrument(s) for s in ("BTCUSDT", "ETHUSDT", "AAAUSDT")]
    page2 = [_instrument(s) for s in ("ZZZUSDT",)]
    turnover = {
        "BTCUSDT": "9000000000", "ETHUSDT": "5000000000",
        "ZZZUSDT": "8000000000", "AAAUSDT": "10",  # alphabetically first, but nearly no volume
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/market/tickers":
            rows = [{"symbol": s, "turnover24h": v} for s, v in turnover.items()]
            return httpx.Response(200, json={"retCode": 0, "result": {"list": rows}})
        cursor = request.url.params.get("cursor")
        if not cursor:
            return httpx.Response(
                200, json={"retCode": 0, "result": {"list": page1, "nextPageCursor": "c2"}}
            )
        return httpx.Response(
            200, json={"retCode": 0, "result": {"list": page2, "nextPageCursor": ""}}
        )

    instruments = _client(handler).list_linear_perpetuals()
    by_symbol = {i.symbol: i for i in instruments}
    # Both pages merged.
    assert set(by_symbol) == {"BTCUSDT", "ETHUSDT", "AAAUSDT", "ZZZUSDT"}
    # 24h quote volume populated from tickers (not left at the default None).
    assert by_symbol["BTCUSDT"].quote_volume_24h == 9_000_000_000.0
    assert by_symbol["AAAUSDT"].quote_volume_24h == 10.0


def test_selection_is_volume_ranked_not_alphabetical() -> None:
    # AAAUSDT sorts first alphabetically but is illiquid; ZZZUSDT is high-volume. With volume
    # populated, a size-3 universe must pick BTC/ETH (context) + ZZZ, never AAA.
    page = [_instrument(s) for s in ("BTCUSDT", "ETHUSDT", "AAAUSDT", "ZZZUSDT")]
    turnover = {
        "BTCUSDT": "9000000000", "ETHUSDT": "5000000000",
        "ZZZUSDT": "8000000000", "AAAUSDT": "10",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/market/tickers":
            rows = [{"symbol": s, "turnover24h": v} for s, v in turnover.items()]
            return httpx.Response(200, json={"retCode": 0, "result": {"list": rows}})
        return httpx.Response(
            200, json={"retCode": 0, "result": {"list": page, "nextPageCursor": ""}}
        )

    discovery = acq.discover_symbols(_client(handler))
    assert discovery["source"] == "public_api"
    selection = acq.select_symbols(discovery, size=3)
    assert selection["selected"] == ["BTCUSDT", "ETHUSDT", "ZZZUSDT"]
    assert "AAAUSDT" not in selection["selected"]


def test_fetch_1m_pages_full_range_despite_end_anchored_bybit() -> None:
    # Bybit's kline endpoint is end-anchored: with `end` set it returns the NEWEST page, with
    # `start` only it returns the OLDEST page from the cursor. The mock reproduces both so that a
    # regression to passing `end` (which only ever returns the final 1000 bars) fails this test.
    base = int(datetime(2024, 3, 1, tzinfo=UTC).timestamp() * 1000)
    total = 2500  # > 2 pages of 1000

    def row(i: int) -> list[str]:
        ts = base + i * _MIN_MS
        return [str(ts), "1", "2", "0.5", "1.5", "10", "100"]

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.params
        start_ms = int(p["start"]) if "start" in p else None
        end_ms = int(p["end"]) if "end" in p else None
        if end_ms is not None:  # end-anchored: newest 1000 bars ending at end (the buggy path)
            hi = min(total - 1, (end_ms - base) // _MIN_MS)
            idxs = range(max(0, hi - 999), hi + 1)
        else:  # start-anchored: oldest 1000 bars from the cursor (the correct path)
            lo = max(0, (start_ms - base) // _MIN_MS) if start_ms is not None else 0
            idxs = range(lo, min(total, lo + 1000))
        rows = [row(i) for i in reversed(idxs)]  # Bybit returns newest-first
        return httpx.Response(200, json={"retCode": 0, "result": {"list": rows}})

    start = datetime(2024, 3, 1, tzinfo=UTC)
    end = start + timedelta(minutes=total - 1)
    klines = _client(handler).fetch_1m("BTCUSDT", start=start, end=end)
    assert len(klines) == total  # the whole range, not just the final 1000 bars
    assert klines[0].open_time == start and klines[-1].open_time == end
    steps = {(klines[i].open_time - klines[i - 1].open_time) for i in range(1, len(klines))}
    assert steps == {timedelta(minutes=1)}  # contiguous, ascending, de-duplicated


def test_discovery_falls_back_when_tickers_endpoint_errors() -> None:
    # A tickers failure must not silently produce an alphabetical universe: discover_symbols
    # catches it and reports the safe static fallback (dashboard shows WARN, never a false PASS).
    page = [_instrument("BTCUSDT")]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/market/tickers":
            return httpx.Response(500, json={"retCode": 10001, "result": {}})
        return httpx.Response(
            200, json={"retCode": 0, "result": {"list": page, "nextPageCursor": ""}}
        )

    discovery = acq.discover_symbols(_client(handler))
    assert discovery["source"] == "fallback_static"
    assert "public_api_error" in str(discovery["fallback_reason"])
