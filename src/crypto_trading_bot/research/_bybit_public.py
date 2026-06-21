"""Real public Bybit adapter for acquisition (P2H) - public endpoints only, no API key.

Isolated here so the rest of the research package never imports an exchange client directly. It
wraps the existing public kline adapter and adds public instruments-info discovery. It never sends
credentials, never touches account/position/balance data, and never places orders.
"""

from __future__ import annotations

from datetime import datetime

import httpx

from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.exchange.bybit.public import BybitPublicMarketData
from crypto_trading_bot.research.acquisition import InstrumentInfo

_INSTRUMENTS_PATH = "/v5/market/instruments-info"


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
        return self._klines.fetch_klines(symbol, "1m", start=start, end=end, limit=1000)

    def close(self) -> None:
        self._http.close()
