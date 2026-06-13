"""Data-quality checks: duplicates, gaps, staleness."""

from __future__ import annotations

from crypto_trading_bot.data.quality import (
    assess_quality,
    dedupe_klines,
    find_duplicate_open_times,
    find_gaps,
    is_stale,
    klines_are_stale,
)
from crypto_trading_bot.domain.market_data import Timeframe, utc_from_millis
from tests.conftest import make_kline

MIN = 60_000


def test_find_duplicates_and_dedupe() -> None:
    klines = [make_kline(open_ms=0), make_kline(open_ms=0), make_kline(open_ms=MIN)]
    dups = find_duplicate_open_times(klines)
    assert dups == [utc_from_millis(0)]

    deduped = dedupe_klines(klines)
    assert len(deduped) == 2
    assert [k.open_time for k in deduped] == [utc_from_millis(0), utc_from_millis(MIN)]


def test_dedupe_is_order_independent() -> None:
    a, b, c = make_kline(open_ms=0), make_kline(open_ms=MIN), make_kline(open_ms=2 * MIN)
    assert dedupe_klines([c, a, b]) == dedupe_klines([a, b, c])


def test_find_gaps_detects_missing_candles() -> None:
    # minutes 0, 1, then jump to 4 -> minutes 2 and 3 are missing.
    klines = [make_kline(open_ms=0), make_kline(open_ms=MIN), make_kline(open_ms=4 * MIN)]
    gaps = find_gaps(klines, Timeframe.m1)
    assert len(gaps) == 1
    assert gaps[0].missing == 2
    assert gaps[0].previous_open_time == utc_from_millis(MIN)
    assert gaps[0].next_open_time == utc_from_millis(4 * MIN)


def test_no_gaps_for_contiguous_series() -> None:
    klines = [make_kline(open_ms=i * MIN) for i in range(5)]
    assert find_gaps(klines, Timeframe.m1) == []


def test_is_stale_pure_function() -> None:
    last_close = utc_from_millis(MIN)  # closes at t=60s
    assert is_stale(last_close_time=last_close, now=utc_from_millis(200_000), max_age_seconds=120)
    assert not is_stale(
        last_close_time=last_close, now=utc_from_millis(120_000), max_age_seconds=120
    )


def test_klines_are_stale() -> None:
    klines = [make_kline(open_ms=i * MIN) for i in range(3)]  # last opens at t=120s, closes 180s
    fresh_now = utc_from_millis(200_000)
    stale_now = utc_from_millis(10_000_000)
    assert not klines_are_stale(klines, now=fresh_now, timeframe=Timeframe.m1, max_intervals=2)
    assert klines_are_stale(klines, now=stale_now, timeframe=Timeframe.m1, max_intervals=2)
    # An empty series is considered stale.
    assert klines_are_stale([], now=fresh_now, timeframe=Timeframe.m1)


def test_assess_quality_report() -> None:
    klines = [
        make_kline(open_ms=0),
        make_kline(open_ms=0),  # duplicate
        make_kline(open_ms=MIN),
        make_kline(open_ms=4 * MIN),  # gap at 2,3
    ]
    report = assess_quality(klines, timeframe=Timeframe.m1, now=utc_from_millis(5 * MIN))
    assert report.duplicates
    assert report.gaps
    assert report.ok is False
    assert report.count == 4
