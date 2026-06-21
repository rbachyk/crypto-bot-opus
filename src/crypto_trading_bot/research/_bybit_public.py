"""Real public Bybit adapter for acquisition (P2H) - public endpoints only, no API key.

Isolated here so the rest of the research package never imports an exchange client directly. It
wraps the existing public kline adapter and adds public instruments-info discovery. It never sends
credentials, never touches account/position/balance data, and never places orders.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.exchange.bybit.public import BybitPublicMarketData
from crypto_trading_bot.research.acquisition import InstrumentInfo

_INSTRUMENTS_PATH = "/v5/market/instruments-info"
_PAGE_LIMIT = 1000  # Bybit caps a kline page at 1000 rows
_MAX_PAGES = 200  # safety cap: 200k 1m bars (~138 days) per symbol
_MINUTE = timedelta(minutes=1)


class BybitPublicAcquisitionClient:
    """Public-only Bybit client: list linear perpetuals + fetch 1m klines."""

    def __init__(self, *, base_url: str = "https://api.bybit.com", timeout: float = 20.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout)
        # allowed_symbols=None disables the single-symbol allow-list so all 50 can be fetched.
        self._klines = BybitPublicMarketData(
            http=self._http, base_url=base_url, category="linear", allowed_symbols=None,
        )

    def list_linear_perpetuals(self) -> list[InstrumentInfo]:
        resp = self._http.get(
            f"{self._base_url}{_INSTRUMENTS_PATH}", params={"category": "linear"}
        )
        resp.raise_for_status()
        rows = (resp.json().get("result") or {}).get("list") or []
        out: list[InstrumentInfo] = []
        for r in rows:
            out.append(
                InstrumentInfo(
                    symbol=str(r.get("symbol", "")),
                    status=str(r.get("status", "")),
                    base_coin=str(r.get("baseCoin", "")),
                    quote_coin=str(r.get("quoteCoin", "")),
                    launch_time=str(r.get("launchTime")) if r.get("launchTime") else None,
                )
            )
        return out

    def fetch_1m(
        self, symbol: str, *, start: datetime | None, end: datetime | None
    ) -> list[Kline]:
        """Fetch 1m klines for the full [start, end] range, paginating forward 1000 bars per page.

        A single Bybit page returns at most 1000 rows, so a 30-60 day 1m pull needs many pages. We
        walk a cursor forward from ``start``: each page advances the cursor past the last bar it
        returned, and stops at ``end`` (or when a page returns nothing, or the safety page cap).
        Bars are de-duplicated by ``open_time`` so an overlapping page boundary never double-counts.
        """
        if start is None:
            # No range: a single most-recent page (legacy behaviour).
            return self._klines.fetch_klines(symbol, "1m", start=None, end=end, limit=_PAGE_LIMIT)
        merged: dict[datetime, Kline] = {}
        cursor = start
        for _ in range(_MAX_PAGES):
            page = self._klines.fetch_klines(
                symbol, "1m", start=cursor, end=end, limit=_PAGE_LIMIT
            )
            if not page:
                break
            for k in page:
                merged[k.open_time] = k
            last = page[-1].open_time
            if end is not None and last >= end:
                break
            next_cursor = last + _MINUTE
            if next_cursor <= cursor:  # no forward progress -> stop (avoid an infinite loop)
                break
            cursor = next_cursor
            if len(page) < _PAGE_LIMIT:
                break  # a short page means we have reached the end of available data
        return [merged[t] for t in sorted(merged)]

    def close(self) -> None:
        self._http.close()
