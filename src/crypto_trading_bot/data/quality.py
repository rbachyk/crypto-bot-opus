"""Deterministic market-data quality checks (pure functions, no I/O).

Covers duplicate handling, gap detection, and stale-data detection over a set of
domain :class:`Kline` objects. All functions are deterministic and accept an
injected ``now`` so staleness is testable without wall-clock dependence.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise

from crypto_trading_bot.domain.market_data import Kline, Timeframe, ensure_utc


def sort_klines(klines: Iterable[Kline]) -> list[Kline]:
    """Return klines sorted deterministically by ``open_time``."""
    return sorted(klines, key=lambda k: k.open_time)


def find_duplicate_open_times(klines: Iterable[Kline]) -> list[datetime]:
    """Return the ``open_time`` values that occur more than once (sorted)."""
    counts = Counter(k.open_time for k in klines)
    return sorted(t for t, n in counts.items() if n > 1)


def dedupe_klines(klines: Iterable[Kline]) -> list[Kline]:
    """Return a sorted, de-duplicated list keeping the first kline per ``open_time``.

    Deterministic: input order does not affect the output because we sort by
    ``open_time`` first and then keep the first occurrence of each timestamp.
    """
    ordered = sort_klines(klines)
    seen: set[datetime] = set()
    result: list[Kline] = []
    for kline in ordered:
        if kline.open_time in seen:
            continue
        seen.add(kline.open_time)
        result.append(kline)
    return result


@dataclass(frozen=True)
class Gap:
    """A run of missing candles between two present candles."""

    previous_open_time: datetime
    next_open_time: datetime
    missing: int


def find_gaps(klines: Iterable[Kline], timeframe: Timeframe) -> list[Gap]:
    """Detect missing candles assuming a fixed ``timeframe`` cadence."""
    ordered = dedupe_klines(klines)
    step_ms = timeframe.milliseconds
    gaps: list[Gap] = []
    for current, nxt in pairwise(ordered):
        delta_ms = int((nxt.open_time - current.open_time).total_seconds() * 1000)
        if delta_ms > step_ms:
            missing = delta_ms // step_ms - 1
            if missing > 0:
                gaps.append(Gap(current.open_time, nxt.open_time, missing))
    return gaps


def seconds_since(reference: datetime, now: datetime) -> float:
    """Seconds between ``reference`` and ``now`` (both normalized to UTC)."""
    return (ensure_utc(now) - ensure_utc(reference)).total_seconds()


def is_stale(*, last_close_time: datetime, now: datetime, max_age_seconds: float) -> bool:
    """True if the most recent candle closed more than ``max_age_seconds`` ago."""
    return seconds_since(last_close_time, now) > max_age_seconds


def klines_are_stale(
    klines: Iterable[Kline],
    *,
    now: datetime,
    timeframe: Timeframe,
    max_intervals: float = 2.0,
) -> bool:
    """True if there are no klines or the latest is more than ``max_intervals`` old."""
    ordered = sort_klines(klines)
    if not ordered:
        return True
    last = ordered[-1]
    return is_stale(
        last_close_time=last.close_time,
        now=now,
        max_age_seconds=timeframe.seconds * max_intervals,
    )


@dataclass(frozen=True)
class QualityReport:
    count: int
    duplicates: list[datetime]
    gaps: list[Gap]
    stale: bool
    first_open_time: datetime | None = None
    last_open_time: datetime | None = None
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.duplicates and not self.gaps and not self.stale


def assess_quality(
    klines: Iterable[Kline],
    *,
    timeframe: Timeframe,
    now: datetime | None = None,
    max_intervals: float = 2.0,
) -> QualityReport:
    """Produce a deterministic quality report for a kline series."""
    materialized = list(klines)
    ordered = sort_klines(materialized)
    duplicates = find_duplicate_open_times(materialized)
    gaps = find_gaps(materialized, timeframe)
    stale = (
        klines_are_stale(materialized, now=now, timeframe=timeframe, max_intervals=max_intervals)
        if now is not None
        else False
    )

    issues: list[str] = []
    if duplicates:
        issues.append(f"{len(duplicates)} duplicate open_time(s)")
    if gaps:
        issues.append(f"{len(gaps)} gap(s), {sum(g.missing for g in gaps)} missing candle(s)")
    if stale:
        issues.append("data is stale")

    return QualityReport(
        count=len(ordered),
        duplicates=duplicates,
        gaps=gaps,
        stale=stale,
        first_open_time=ordered[0].open_time if ordered else None,
        last_open_time=ordered[-1].open_time if ordered else None,
        issues=issues,
    )
