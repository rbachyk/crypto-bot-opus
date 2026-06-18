"""Paginated public fetch helpers for the carry research tools (funding + klines).

Bybit's public endpoints return at most one page (newest-first) per call, so the carry
scripts page backwards by narrowing the upper time bound. These helpers are shared by
``run_funding_carry``, ``run_basis_carry``, and ``run_carry_scan`` so the pagination logic
lives in one tested place and every tool works for **any** Bybit symbol, not just ETHUSDT.

Read-only: no API key, no orders. The client is injected so tests can run offline.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import TypeVar

from crypto_trading_bot.domain.market_data import FundingRate, Kline, MarketDataError, Timeframe
from crypto_trading_bot.exchange.bybit import BybitPublicMarketData

_FUNDING_PAGE = 200
_KLINE_PAGE = 1000
_MAX_PAGES = 10000  # defensive cap (≈ 10M rows) — loop also stops on a short/empty page
_RATE_LIMIT_MARKERS = ("10006", "rate limit", "too many visits")

_T = TypeVar("_T")


def _is_rate_limit(exc: MarketDataError) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _RATE_LIMIT_MARKERS)


def _with_retry(
    call: Callable[[], _T], *, pace_seconds: float, max_retries: int, sleep: Callable[[float], None]
) -> _T:
    """Run ``call`` with exponential backoff on Bybit rate-limit errors, then pace.

    ``sleep`` is injected so tests run instantly; only *rate-limit* errors are retried —
    other :class:`MarketDataError`s propagate immediately.
    """
    for attempt in range(max_retries + 1):
        try:
            result = call()
        except MarketDataError as exc:
            if not _is_rate_limit(exc) or attempt == max_retries:
                raise
            sleep(min(2.0**attempt, 30.0))
            continue
        if pace_seconds > 0:
            sleep(pace_seconds)
        return result
    raise AssertionError("unreachable")  # pragma: no cover


def fetch_all_funding(
    client: BybitPublicMarketData,
    symbol: str,
    *,
    start: datetime,
    end: datetime,
    interval_hours: int = 8,
    pace_seconds: float = 0.0,
    max_retries: int = 6,
    sleep: Callable[[float], None] = time.sleep,
) -> list[FundingRate]:
    """All funding settlements in ``[start, end]``, oldest→newest, de-duplicated.

    ``pace_seconds`` throttles between pages and ``max_retries`` backs off on Bybit
    rate-limit errors so a multi-symbol scan does not trip the public API limit.
    """
    by_time: dict[datetime, FundingRate] = {}
    cursor_end = end
    for _ in range(_MAX_PAGES):
        page = _with_retry(
            partial(
                client.fetch_funding_history,
                symbol,
                start=start,
                end=cursor_end,
                limit=_FUNDING_PAGE,
                interval_hours=interval_hours,
            ),
            pace_seconds=pace_seconds,
            max_retries=max_retries,
            sleep=sleep,
        )
        if not page:
            break
        for r in page:
            by_time[r.funding_time] = r
        oldest = page[0].funding_time
        if oldest <= start or len(page) < _FUNDING_PAGE:
            break
        cursor_end = oldest - timedelta(milliseconds=1)
    return sorted(by_time.values(), key=lambda r: r.funding_time)


def fetch_all_klines(
    client: BybitPublicMarketData,
    symbol: str,
    timeframe: Timeframe,
    *,
    start: datetime,
    end: datetime,
    pace_seconds: float = 0.0,
    max_retries: int = 6,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Kline]:
    """All klines in ``[start, end]``, oldest→newest, de-duplicated.

    ``pace_seconds``/``max_retries`` throttle and back off on rate limits (see
    :func:`fetch_all_funding`).
    """
    by_time: dict[datetime, Kline] = {}
    cursor_end = end
    step = timedelta(milliseconds=timeframe.milliseconds)
    for _ in range(_MAX_PAGES):
        page = _with_retry(
            partial(
                client.fetch_klines,
                symbol,
                timeframe,
                start=start,
                end=cursor_end,
                limit=_KLINE_PAGE,
            ),
            pace_seconds=pace_seconds,
            max_retries=max_retries,
            sleep=sleep,
        )
        if not page:
            break
        for k in page:
            by_time[k.open_time] = k
        oldest = page[0].open_time
        if oldest <= start or len(page) < _KLINE_PAGE:
            break
        cursor_end = oldest - step
    return sorted(by_time.values(), key=lambda k: k.open_time)
