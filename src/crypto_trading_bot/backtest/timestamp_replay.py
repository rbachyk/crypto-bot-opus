"""Timestamp-aligned multi-symbol replay (CLAUDE.md §8).

The old multi-symbol runner aligned symbols by array index: it truncated every series to the
shortest and read ``candles[symbol][i]`` for all symbols at once. That silently misaligns symbols
with different launch dates, gaps, or missing bars - index ``1000`` for one symbol can be a
different wall-clock time than index ``1000`` for another, producing optimistic, meaningless
simulations.

This module replays by **event time** instead. It builds one global timeline from the union of all
symbols' candle open-times and, at each timestamp, exposes only the symbols that actually have a
candle there *and* have passed warmup. Symbols with gaps do not break the replay - they simply have
no event at the missing timestamps. A symbol becomes tradeable only after ``first_valid_time +
warmup`` (CLAUDE.md §6, §8), so a freshly-listed symbol cannot trade on day one.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

from crypto_trading_bot.domain.market_data import Kline


@dataclass(frozen=True)
class SymbolGap:
    """A detected gap in a symbol's series (missing one or more expected candles)."""

    symbol: str
    previous_open: datetime
    next_open: datetime
    missing_bars: int


@dataclass(frozen=True)
class TimelineStep:
    """One event-time step: the timestamp and the symbols with a tradeable candle there."""

    timestamp: datetime
    # Symbol -> its candle at this timestamp, for symbols that are active (warmed-up) here.
    active: dict[str, Kline]
    # Symbol -> its candle at this timestamp, for symbols present but still warming up.
    warming_up: dict[str, Kline]


class TimestampReplay:
    """Event-time replay over a basket. Pure/deterministic given its candle inputs.

    ``warmup_bars`` is the number of a symbol's own closed candles required before it is tradeable
    (a symbol becomes active on the bar whose 1-based count ``>= warmup_bars``). It may be a single
    int applied to all symbols, or a per-symbol mapping.
    """

    def __init__(
        self,
        candles_by_symbol: Mapping[str, Sequence[Kline]],
        *,
        warmup_bars: int | Mapping[str, int] = 1,
    ) -> None:
        self._symbols = sorted(candles_by_symbol)
        self._klines: dict[str, list[Kline]] = {}
        self._opens: dict[str, list[datetime]] = {}
        self._pos_by_time: dict[str, dict[datetime, int]] = {}
        self._warmup: dict[str, int] = {}

        for symbol in self._symbols:
            ordered = sorted(candles_by_symbol[symbol], key=lambda k: k.open_time)
            self._klines[symbol] = ordered
            self._opens[symbol] = [k.open_time for k in ordered]
            self._pos_by_time[symbol] = {k.open_time: i for i, k in enumerate(ordered)}
            self._warmup[symbol] = (
                warmup_bars if isinstance(warmup_bars, int) else warmup_bars.get(symbol, 1)
            )

        # Global timeline = sorted union of every symbol's candle open-times.
        all_times: set[datetime] = set()
        for opens in self._opens.values():
            all_times.update(opens)
        self._timeline: list[datetime] = sorted(all_times)

    @property
    def symbols(self) -> list[str]:
        return list(self._symbols)

    def timeline(self) -> list[datetime]:
        """The global event-time line (sorted unique open-times across all symbols)."""
        return list(self._timeline)

    def candle_at(self, symbol: str, timestamp: datetime) -> Kline | None:
        """The symbol's candle whose open-time is exactly ``timestamp``, or ``None``."""
        pos = self._pos_by_time.get(symbol, {}).get(timestamp)
        return None if pos is None else self._klines[symbol][pos]

    def bar_count_until(self, symbol: str, timestamp: datetime) -> int:
        """How many of the symbol's candles have open-time ``<= timestamp`` (1-based count)."""
        opens = self._opens.get(symbol)
        if not opens:
            return 0
        return bisect_right(opens, timestamp)

    def is_active(self, symbol: str, timestamp: datetime) -> bool:
        """Whether the symbol is past warmup at ``timestamp`` (candle present + enough history)."""
        if self.candle_at(symbol, timestamp) is None:
            return False
        return self.bar_count_until(symbol, timestamp) >= self._warmup.get(symbol, 1)

    def history_until(self, symbol: str, timestamp: datetime) -> list[Kline]:
        """All of the symbol's candles with open-time ``<= timestamp`` (for strategy evaluation)."""
        opens = self._opens.get(symbol)
        if not opens:
            return []
        return self._klines[symbol][: bisect_right(opens, timestamp)]

    def next_candle(self, symbol: str, after: datetime) -> Kline | None:
        """The symbol's first candle with open-time strictly after ``after`` (next-bar fill)."""
        opens = self._opens.get(symbol)
        if not opens:
            return None
        idx = bisect_right(opens, after)
        if idx >= len(opens):
            return None
        return self._klines[symbol][idx]

    def steps(self) -> Iterator[TimelineStep]:
        """Yield one :class:`TimelineStep` per global timestamp, in chronological order."""
        for timestamp in self._timeline:
            active: dict[str, Kline] = {}
            warming_up: dict[str, Kline] = {}
            for symbol in self._symbols:
                candle = self.candle_at(symbol, timestamp)
                if candle is None:
                    continue
                if self.bar_count_until(symbol, timestamp) >= self._warmup.get(symbol, 1):
                    active[symbol] = candle
                else:
                    warming_up[symbol] = candle
            yield TimelineStep(timestamp=timestamp, active=active, warming_up=warming_up)

    def gaps(self, symbol: str) -> list[SymbolGap]:
        """Detect missing-candle gaps in a symbol's series using its modal bar spacing."""
        opens = self._opens.get(symbol, [])
        if len(opens) < 3:
            return []
        spacing = _modal_spacing_seconds(opens)
        if spacing <= 0:
            return []
        out: list[SymbolGap] = []
        for prev, nxt in pairwise(opens):
            delta = (nxt - prev).total_seconds()
            missing = round(delta / spacing) - 1
            if missing >= 1:
                out.append(
                    SymbolGap(
                        symbol=symbol, previous_open=prev, next_open=nxt, missing_bars=int(missing)
                    )
                )
        return out


def _modal_spacing_seconds(opens: list[datetime]) -> float:
    """The most common gap (seconds) between consecutive open-times - the expected bar spacing."""
    counts: dict[float, int] = {}
    for prev, nxt in pairwise(opens):
        delta = (nxt - prev).total_seconds()
        if delta > 0:
            counts[delta] = counts.get(delta, 0) + 1
    if not counts:
        return 0.0
    return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]
