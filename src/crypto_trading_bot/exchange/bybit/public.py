"""Bybit v5 **public** market-data adapter.

Uses only public endpoints (``/v5/market/kline``); no API key is sent and no
orders are placed. The HTTP client is injectable so tests can run fully offline
via ``httpx.MockTransport``.

Bybit returns kline rows newest-first as:
``[startMs, open, high, low, close, volume, turnover]`` (all strings).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

from crypto_trading_bot.domain.market_data import (
    Exchange,
    FundingRate,
    Kline,
    MarketDataError,
    Timeframe,
    ensure_utc,
    utc_from_millis,
    validate_symbol,
)
from crypto_trading_bot.exchange.base import PublicMarketDataClient

DEFAULT_BASE_URL = "https://api.bybit.com"
# Phase 3 scope: ETHUSDT on the USDT-perpetual (linear) market.
DEFAULT_ALLOWED_SYMBOLS = frozenset({"ETHUSDT"})
BYBIT_MAX_LIMIT = 1000
BYBIT_FUNDING_MAX_LIMIT = 200  # /v5/market/funding/history caps at 200 rows/page


def map_bybit_kline_row(
    row: list[Any],
    *,
    symbol: str,
    timeframe: Timeframe,
    exchange: Exchange = Exchange.bybit,
    category: str | None = None,
) -> Kline:
    """Map one raw Bybit kline row into a normalized :class:`Kline`."""
    if len(row) < 6:
        raise MarketDataError(f"Malformed Bybit kline row (need >=6 fields): {row!r}")
    start_ms = int(row[0])
    open_time = utc_from_millis(start_ms)
    close_time = utc_from_millis(start_ms + timeframe.milliseconds)
    turnover = Decimal(str(row[6])) if len(row) > 6 and row[6] is not None else None
    return Kline(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time,
        open=Decimal(str(row[1])),
        high=Decimal(str(row[2])),
        low=Decimal(str(row[3])),
        close=Decimal(str(row[4])),
        volume=Decimal(str(row[5])),
        turnover=turnover,
        source={
            "provider": "bybit",
            "category": category,
            "interval": timeframe.bybit_interval,
        },
    )


class BybitPublicMarketData(PublicMarketDataClient):
    """Read-only Bybit public market-data client."""

    exchange = Exchange.bybit

    def __init__(
        self,
        *,
        http: httpx.Client | None = None,
        base_url: str = DEFAULT_BASE_URL,
        category: str = "linear",
        allowed_symbols: set[str] | frozenset[str] | None = DEFAULT_ALLOWED_SYMBOLS,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.category = category
        self.allowed_symbols = set(allowed_symbols) if allowed_symbols is not None else None
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> BybitPublicMarketData:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fetch_klines(
        self,
        symbol: str,
        timeframe: Timeframe | str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = BYBIT_MAX_LIMIT,
    ) -> list[Kline]:
        sym = validate_symbol(symbol, allowed=self.allowed_symbols)
        tf = (
            timeframe if isinstance(timeframe, Timeframe) else Timeframe.from_string(str(timeframe))
        )

        params: dict[str, Any] = {
            "category": self.category,
            "symbol": sym,
            "interval": tf.bybit_interval,
            "limit": max(1, min(int(limit), BYBIT_MAX_LIMIT)),
        }
        if start is not None:
            params["start"] = int(ensure_utc(start).timestamp() * 1000)
        if end is not None:
            params["end"] = int(ensure_utc(end).timestamp() * 1000)

        try:
            response = self._http.get(f"{self.base_url}/v5/market/kline", params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MarketDataError(f"Bybit request failed: {exc}") from exc

        body = response.json()
        ret_code = body.get("retCode")
        if ret_code not in (0, None):
            raise MarketDataError(
                f"Bybit API error retCode={ret_code} retMsg={body.get('retMsg')!r}"
            )

        rows = (body.get("result") or {}).get("list") or []
        klines = [
            map_bybit_kline_row(row, symbol=sym, timeframe=tf, category=self.category)
            for row in rows
        ]
        # Bybit returns newest-first; normalize to deterministic ascending order.
        klines.sort(key=lambda k: k.open_time)
        return klines

    def fetch_funding_history(
        self,
        symbol: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = BYBIT_FUNDING_MAX_LIMIT,
        interval_hours: int = 8,
    ) -> list[FundingRate]:
        """Public funding-rate history (``/v5/market/funding/history``). No API key.

        Returns settlements oldest→newest (Bybit returns newest-first). One page caps at
        200 rows; the caller paginates by narrowing ``end`` across calls.
        """
        sym = validate_symbol(symbol, allowed=self.allowed_symbols)
        params: dict[str, Any] = {
            "category": self.category,
            "symbol": sym,
            "limit": max(1, min(int(limit), BYBIT_FUNDING_MAX_LIMIT)),
        }
        if start is not None:
            params["startTime"] = int(ensure_utc(start).timestamp() * 1000)
        if end is not None:
            params["endTime"] = int(ensure_utc(end).timestamp() * 1000)

        try:
            response = self._http.get(f"{self.base_url}/v5/market/funding/history", params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MarketDataError(f"Bybit request failed: {exc}") from exc

        body = response.json()
        ret_code = body.get("retCode")
        if ret_code not in (0, None):
            raise MarketDataError(
                f"Bybit API error retCode={ret_code} retMsg={body.get('retMsg')!r}"
            )

        rows = (body.get("result") or {}).get("list") or []
        rates = [
            FundingRate(
                exchange=self.exchange,
                symbol=sym,
                funding_time=utc_from_millis(int(row["fundingRateTimestamp"])),
                rate=Decimal(str(row["fundingRate"])),
                interval_hours=interval_hours,
                source={"provider": "bybit", "category": self.category},
            )
            for row in rows
        ]
        rates.sort(key=lambda r: r.funding_time)
        return rates
