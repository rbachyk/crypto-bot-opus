"""Real public Bybit adapter for acquisition (P2H) - public endpoints only, no API key.

Isolated here so the rest of the research package never imports an exchange client directly. It
wraps the existing public kline adapter and adds public instruments-info discovery. It never sends
credentials, never touches account/position/balance data, and never places orders.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import httpx

from crypto_trading_bot.domain.market_data import Kline, MarketDataError
from crypto_trading_bot.exchange.bybit.public import BybitPublicMarketData
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.research.acquisition import InstrumentInfo

logger = get_logger(__name__)

_INSTRUMENTS_PATH = "/v5/market/instruments-info"
_TICKERS_PATH = "/v5/market/tickers"
_PAGE_LIMIT = 1000  # Bybit caps a kline page at 1000 rows
_INSTRUMENTS_PAGE_LIMIT = 1000  # instruments-info max page size (default is only 500)
_MAX_INSTRUMENT_PAGES = 20  # safety cap: 20k instruments is far above the real linear universe
# The per-symbol page budget is derived from the requested span (1 page = 1000 1m bars); this is
# the absolute backstop only, bounding a runaway loop (~15 years of 1m bars). A fixed small cap
# here used to silently truncate multi-year pulls to ~277 days.
_ABS_MAX_PAGES = 8000
_PAGE_BUDGET_MARGIN = 8  # extra pages beyond the exact span (covers gaps / partial final page)
# Steady inter-page throttle. A multi-year, 50-symbol pull is 100k+ requests; Bybit returns
# retCode 10006 ("Too many visits") if we burst too fast. ~7 req/s stays well under the public
# limit; the page-level backoff below is the safety net when a 10006 still slips through.
_DEFAULT_PAGE_DELAY_SECONDS = 0.15
# Page-level retry on a rate-limit (10006): pause and re-fetch the SAME page (preserving all prior
# pages), instead of letting the error abort the whole symbol and restart it from scratch (which
# re-hammers the API and amplifies the limit). Exponential backoff, capped.
_RATE_LIMIT_PAGE_RETRIES = 8
_RATE_LIMIT_BACKOFF_START = 1.0
_RATE_LIMIT_BACKOFF_MAX = 60.0
_MINUTE = timedelta(minutes=1)


def _is_rate_limit(exc: MarketDataError) -> bool:
    msg = str(exc).lower()
    return "10006" in msg or "rate limit" in msg or "too many visits" in msg


def _env_float(name: str, default: float) -> float:
    import os

    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class BybitPublicAcquisitionClient:
    """Public-only Bybit client: list linear perpetuals + fetch 1m klines."""

    # Class default so test clients built via ``__new__`` (bypassing ``__init__``) never sleep.
    _page_delay_seconds: float = 0.0

    def __init__(
        self,
        *,
        base_url: str = "https://api.bybit.com",
        timeout: float = 20.0,
        http: httpx.Client | None = None,
        page_delay_seconds: float | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = http or httpx.Client(timeout=timeout)
        # Steady inter-page throttle. Tunable via BYBIT_PAGE_DELAY_SECONDS for the (possibly
        # IP-shared) VPS: raise it if Bybit 10006s persist, lower it to speed a clean download up.
        self._page_delay_seconds = (
            page_delay_seconds if page_delay_seconds is not None
            else _env_float("BYBIT_PAGE_DELAY_SECONDS", _DEFAULT_PAGE_DELAY_SECONDS)
        )
        # allowed_symbols=None disables the single-symbol allow-list so all 50 can be fetched.
        self._klines = BybitPublicMarketData(
            http=self._http, base_url=base_url, category="linear", allowed_symbols=None,
        )

    def list_linear_perpetuals(self) -> list[InstrumentInfo]:
        """List every linear perpetual with its 24h quote volume.

        ``instruments-info`` is paginated (default 500/page) and carries no volume, so symbol
        selection by "top 50 by quote volume" needs the ``tickers`` endpoint too: we page through
        all instruments and merge each symbol's ``turnover24h`` (24h quote volume in USDT). Without
        this, every instrument would rank with volume 0 and selection would silently fall back to
        alphabetical order rather than the most-liquid 50.
        """
        turnover = self._fetch_turnover_24h()
        out: list[InstrumentInfo] = []
        for r in self._iter_instruments():
            symbol = str(r.get("symbol", ""))
            out.append(
                InstrumentInfo(
                    symbol=symbol,
                    status=str(r.get("status", "")),
                    base_coin=str(r.get("baseCoin", "")),
                    quote_coin=str(r.get("quoteCoin", "")),
                    launch_time=str(r.get("launchTime")) if r.get("launchTime") else None,
                    quote_volume_24h=turnover.get(symbol),
                )
            )
        return out

    def _iter_instruments(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        cursor: str | None = None
        for _ in range(_MAX_INSTRUMENT_PAGES):
            params: dict[str, str | int] = {
                "category": "linear", "limit": _INSTRUMENTS_PAGE_LIMIT,
            }
            if cursor:
                params["cursor"] = cursor
            resp = self._http.get(f"{self._base_url}{_INSTRUMENTS_PATH}", params=params)
            resp.raise_for_status()
            result = resp.json().get("result") or {}
            rows.extend(result.get("list") or [])
            cursor = result.get("nextPageCursor") or None
            if not cursor:
                break
        return rows

    def fetch_turnover_24h(self) -> dict[str, float]:
        """Public 24h quote volume per symbol (P2L live health feed). Read-only public endpoint."""
        return self._fetch_turnover_24h()

    def _fetch_turnover_24h(self) -> dict[str, float]:
        """24h quote volume per symbol from the public tickers endpoint (one un-paged call)."""
        resp = self._http.get(f"{self._base_url}{_TICKERS_PATH}", params={"category": "linear"})
        resp.raise_for_status()
        rows = (resp.json().get("result") or {}).get("list") or []
        out: dict[str, float] = {}
        for r in rows:
            symbol = str(r.get("symbol", ""))
            try:
                out[symbol] = float(str(r.get("turnover24h")))
            except (TypeError, ValueError):
                continue
        return out

    def fetch_1m(
        self, symbol: str, *, start: datetime | None, end: datetime | None
    ) -> list[Kline]:
        """Fetch 1m klines for the full [start, end] range, paginating forward 1000 bars per page.

        A single Bybit page returns at most 1000 rows, so a 30-60 day 1m pull needs many pages.
        Bybit's kline endpoint is **end-anchored**: when both ``start`` and ``end`` are passed it
        returns the *newest* 1000 bars ending at ``end``, not the oldest from ``start`` - so paging
        with both bounds would only ever return the final 1000 minutes. To walk forward we pass
        ``start`` only (which returns the oldest 1000 bars from the cursor, ascending), advance the
        cursor past the last bar, drop anything beyond ``end``, and stop once we reach ``end`` (or a
        page is empty/short, or the safety cap). Bars are de-duplicated by ``open_time``.
        """
        if start is None:
            # No range: a single most-recent page (legacy behaviour).
            return self._klines.fetch_klines(symbol, "1m", start=None, end=end, limit=_PAGE_LIMIT)
        merged: dict[datetime, Kline] = {}
        cursor = start
        for _ in range(self._page_budget(start, end)):
            page = self._fetch_page(symbol, cursor)
            if not page:
                break
            for k in page:
                if end is not None and k.open_time > end:
                    continue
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
            if self._page_delay_seconds > 0:
                time.sleep(self._page_delay_seconds)  # throttle a long multi-year pull
        return [merged[t] for t in sorted(merged)]

    def _fetch_page(self, symbol: str, cursor: datetime) -> list[Kline]:
        """Fetch one ascending 1000-bar page from ``cursor``, retrying on rate-limit (10006).

        ``end=None`` so Bybit returns the OLDEST bars from the cursor ascending (forward paging),
        not the newest ending at ``end``; the requested end is enforced client-side by the caller.
        A rate-limit error pauses and re-fetches the same page so the symbol's accumulated pages are
        preserved (the alternative - letting it bubble up - restarts the whole multi-year symbol).
        """
        delay = _RATE_LIMIT_BACKOFF_START
        for attempt in range(_RATE_LIMIT_PAGE_RETRIES):
            try:
                return self._klines.fetch_klines(
                    symbol, "1m", start=cursor, end=None, limit=_PAGE_LIMIT
                )
            except MarketDataError as exc:
                if not _is_rate_limit(exc) or attempt == _RATE_LIMIT_PAGE_RETRIES - 1:
                    raise
                logger.warning(
                    "kline_page_rate_limited",
                    symbol=symbol, cursor=cursor.isoformat(),
                    attempt=attempt + 1, backoff_seconds=delay,
                )
                time.sleep(delay)
                delay = min(delay * 2, _RATE_LIMIT_BACKOFF_MAX)
        return []  # unreachable: the final attempt either returns or re-raises

    @staticmethod
    def _page_budget(start: datetime, end: datetime | None) -> int:
        """Pages to span ``[start, end]`` at 1000 1m bars/page, with margin + a hard backstop.

        Derived from the actual requested range so multi-year pulls are never silently truncated
        (the old fixed ~277-day cap was the cause of fast, incomplete downloads).
        """
        finish = end or datetime.now(UTC)
        span_minutes = max(1, int((finish - start).total_seconds() // 60))
        return min(_ABS_MAX_PAGES, span_minutes // _PAGE_LIMIT + _PAGE_BUDGET_MARGIN)

    def close(self) -> None:
        self._http.close()
