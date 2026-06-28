"""Historical 1m CSV ingestion + per-symbol data-quality (P2A).

Loads real Bybit-style historical 1m dumps into :class:`Kline` lists and produces a
:class:`SymbolDataQuality` for each symbol. Robust by design: a malformed file never crashes the
run - the symbol is marked ineligible with a ``rejection_reason`` and reported. No live exchange
calls are ever made here; this reads local files only.

Accepted filenames (per symbol): ``<SYMBOL>_1m.csv``, ``<SYMBOL>-1m.csv``, ``<SYMBOL>.csv``.
Required columns: ``timestamp`` (or ``open_time``), ``open``, ``high``, ``low``, ``close``,
``volume``. Optional: ``quote_volume`` / ``turnover`` (``turnover`` maps to quote volume).
Timestamps may be epoch-ms, epoch-seconds, or an ISO datetime string.
"""

from __future__ import annotations

import csv
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe

_MINUTE = timedelta(minutes=1)
# Eligibility thresholds (CLAUDE.md §6 / CODE_REVIEW C2-1).
MIN_1M_BARS_WARMUP = 1440
MAX_MISSING_PCT = 0.5  # percent
_FILENAME_PATTERNS = ("{s}_1m.csv", "{s}-1m.csv", "{s}.csv")


@dataclass(frozen=True)
class SymbolDataQuality:
    """Per-symbol data-quality metrics for a historical 1m file."""

    symbol: str
    first_timestamp: datetime | None
    last_timestamp: datetime | None
    total_1m_bars: int
    expected_1m_bars: int
    missing_1m_bars: int
    missing_1m_percentage: float
    duplicate_timestamps: int
    invalid_ohlcv_rows: int
    sufficient_for_warmup: bool
    sufficient_for_requested_range: bool
    is_eligible: bool
    rejection_reason: str | None
    quote_volume_7d: Decimal
    quote_volume_30d: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "first_timestamp": self.first_timestamp.isoformat() if self.first_timestamp else None,
            "last_timestamp": self.last_timestamp.isoformat() if self.last_timestamp else None,
            "total_1m_bars": self.total_1m_bars,
            "expected_1m_bars": self.expected_1m_bars,
            "missing_1m_bars": self.missing_1m_bars,
            "missing_1m_percentage": round(self.missing_1m_percentage, 4),
            "duplicate_timestamps": self.duplicate_timestamps,
            "invalid_ohlcv_rows": self.invalid_ohlcv_rows,
            "sufficient_for_warmup": self.sufficient_for_warmup,
            "sufficient_for_requested_range": self.sufficient_for_requested_range,
            "is_eligible": self.is_eligible,
            "rejection_reason": self.rejection_reason,
            "quote_volume_7d": str(self.quote_volume_7d),
            "quote_volume_30d": str(self.quote_volume_30d),
        }


@dataclass(frozen=True)
class LoadResult:
    symbol: str
    candles: list[Kline]
    quality: SymbolDataQuality


def resolve_csv_path(directory: Path, symbol: str) -> Path | None:
    """Find the historical CSV for ``symbol`` under ``directory`` (tries the accepted patterns)."""
    for pattern in _FILENAME_PATTERNS:
        candidate = directory / pattern.format(s=symbol)
        if candidate.is_file():
            return candidate
    return None


def parse_timestamp(value: str) -> datetime:
    """Parse an epoch-ms, epoch-seconds, or ISO datetime string into a UTC-aware datetime."""
    raw = value.strip()
    if raw.lstrip("-").isdigit():
        n = int(raw)
        if n >= 1_000_000_000_000:  # >= ~2001 in milliseconds
            return datetime.fromtimestamp(n / 1000, tz=UTC)
        return datetime.fromtimestamp(n, tz=UTC)
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)


def _ts_field(row: dict[str, str]) -> str:
    for key in ("timestamp", "open_time", "time", "open time"):
        if row.get(key):
            return row[key]
    raise KeyError("no timestamp column (expected 'timestamp' or 'open_time')")


def _quote_volume(row: dict[str, str], volume: Decimal, close: Decimal) -> Decimal:
    for key in ("quote_volume", "turnover", "quotevolume"):
        if row.get(key):
            return Decimal(row[key])
    return volume * close


def load_symbol_csv(
    path: Path,
    symbol: str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> LoadResult:
    """Load + validate one symbol's 1m CSV. Never raises: failures become an ineligible quality."""
    try:
        candles, dups, invalid, qv7, qv30 = _read_and_validate(path, symbol, start, end)
    except (OSError, ValueError, KeyError, InvalidOperation) as exc:
        return LoadResult(symbol, [], _failed_quality(symbol, f"load_error: {type(exc).__name__}"))

    if not candles:
        # Preserve the invalid/duplicate counts so the reason is specific, not just "no_rows".
        empty_reason = (
            _eligibility_reason(invalid, dups, 0.0, warm=False, in_range=False) or "no_rows"
        )
        empty = SymbolDataQuality(
            symbol=symbol, first_timestamp=None, last_timestamp=None, total_1m_bars=0,
            expected_1m_bars=0, missing_1m_bars=0, missing_1m_percentage=0.0,
            duplicate_timestamps=dups, invalid_ohlcv_rows=invalid,
            sufficient_for_warmup=False, sufficient_for_requested_range=False,
            is_eligible=False, rejection_reason=empty_reason,
            quote_volume_7d=qv7, quote_volume_30d=qv30,
        )
        return LoadResult(symbol, [], empty)

    first, last = candles[0].open_time, candles[-1].open_time
    total = len(candles)
    expected = int((last - first) / _MINUTE) + 1
    missing = max(0, expected - total)
    missing_pct = (100.0 * missing / expected) if expected > 0 else 0.0
    warm = total >= MIN_1M_BARS_WARMUP
    # A first candle later than `start` is acceptable: over a long research window a symbol may
    # legitimately list mid-window (or its 1m history starts after its `launchTime` metadata, e.g.
    # XMRUSDT), and the timestamp-aligned backtest activates each symbol when its data begins
    # (CLAUDE.md §8 dynamic activation). Range sufficiency therefore requires INTERNAL completeness
    # (the missing% check) plus data extending through the requested `end` - NOT coverage all the
    # way back to `start`. Warmup + selection listing-age gates guard against too-little history.
    in_range = end is None or last >= end

    reason = _eligibility_reason(invalid, dups, missing_pct, warm=warm, in_range=in_range)
    quality = SymbolDataQuality(
        symbol=symbol, first_timestamp=first, last_timestamp=last,
        total_1m_bars=total, expected_1m_bars=expected, missing_1m_bars=missing,
        missing_1m_percentage=missing_pct, duplicate_timestamps=dups, invalid_ohlcv_rows=invalid,
        sufficient_for_warmup=warm, sufficient_for_requested_range=in_range,
        is_eligible=reason is None, rejection_reason=reason, quote_volume_7d=qv7,
        quote_volume_30d=qv30,
    )
    return LoadResult(symbol, candles if reason is None else [], quality)


def iter_klines(path: Path, symbol: str) -> Iterator[Kline]:
    """Stream a symbol's valid 1m klines ascending, one at a time (bounded memory).

    Yields the same candles :func:`load_symbol_csv` would keep (skip malformed/invalid OHLCV and
    non-increasing/duplicate timestamps) but WITHOUT ever materialising the full list — so a
    multi-year file can be consumed through a rolling window instead of loaded whole. The aggregate
    quality counts (dups/invalid/missing) are not produced here; use the quality path for those.
    """
    prev_ts: datetime | None = None
    with path.open() as fh:
        for raw in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            try:
                ts = parse_timestamp(_ts_field(row))
                o, h, low, c = (Decimal(row[k]) for k in ("open", "high", "low", "close"))
                vol = Decimal(row["volume"])
            except (KeyError, ValueError, InvalidOperation):
                continue  # malformed row -> skip (the quality path counts these as invalid)
            if not _valid_ohlcv(o, h, low, c, vol):
                continue
            if prev_ts is not None and ts <= prev_ts:
                continue  # duplicate / out-of-order
            prev_ts = ts
            yield Kline(
                exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                open_time=ts, close_time=ts + _MINUTE,
                open=o, high=h, low=low, close=c, volume=vol,
                turnover=_quote_volume(row, vol, c),
            )


def _read_and_validate(
    path: Path, symbol: str, start: datetime | None, end: datetime | None
) -> tuple[list[Kline], int, int, Decimal, Decimal]:
    candles: list[Kline] = []
    invalid = 0
    dups = 0
    prev_ts: datetime | None = None
    with path.open() as fh:
        for raw in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            ts = parse_timestamp(_ts_field(row))
            o, h, low, c = (Decimal(row[k]) for k in ("open", "high", "low", "close"))
            vol = Decimal(row["volume"])
            if not _valid_ohlcv(o, h, low, c, vol):
                invalid += 1
                continue
            if prev_ts is not None and ts <= prev_ts:
                if ts == prev_ts:
                    dups += 1
                continue
            prev_ts = ts
            if (start is not None and ts < start) or (end is not None and ts > end):
                continue
            candles.append(
                Kline(
                    exchange=Exchange.bybit, symbol=symbol, timeframe=Timeframe.m1,
                    open_time=ts, close_time=ts + _MINUTE,
                    open=o, high=h, low=low, close=c, volume=vol,
                    turnover=_quote_volume(row, vol, c),
                )
            )
    qv7 = _quote_volume_sum(candles, 7 * 1440)
    qv30 = _quote_volume_sum(candles, 30 * 1440)
    return candles, dups, invalid, qv7, qv30


def _valid_ohlcv(o: Decimal, h: Decimal, low: Decimal, c: Decimal, vol: Decimal) -> bool:
    return (
        o > 0 and h > 0 and low > 0 and c > 0 and vol >= 0
        and h >= max(o, c) and low <= min(o, c)
    )


def _eligibility_reason(
    invalid: int, dups: int, missing_pct: float, *, warm: bool, in_range: bool
) -> str | None:
    if invalid > 0:
        return "invalid_ohlcv_rows"
    if dups > 0:
        return "duplicate_timestamps"
    if missing_pct > MAX_MISSING_PCT:
        return "excessive_missing_bars"
    if not warm:
        return "insufficient_history"
    if not in_range:
        return "insufficient_range"
    return None


def _quote_volume_sum(candles: Sequence[Kline], bars: int) -> Decimal:
    window = candles[-bars:]
    return sum((c.turnover or (c.volume * c.close) for c in window), Decimal("0"))


def missing_symbol_quality(symbol: str) -> SymbolDataQuality:
    """An ineligible quality for a symbol whose CSV is absent (public wrapper for streamers)."""
    return _failed_quality(symbol, "file_not_found")


def _failed_quality(symbol: str, reason: str) -> SymbolDataQuality:
    return SymbolDataQuality(
        symbol=symbol, first_timestamp=None, last_timestamp=None, total_1m_bars=0,
        expected_1m_bars=0, missing_1m_bars=0, missing_1m_percentage=0.0,
        duplicate_timestamps=0, invalid_ohlcv_rows=0, sufficient_for_warmup=False,
        sufficient_for_requested_range=False, is_eligible=False, rejection_reason=reason,
        quote_volume_7d=Decimal("0"), quote_volume_30d=Decimal("0"),
    )


def aggregate_quality(
    quality_by_symbol: Mapping[str, SymbolDataQuality],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, object]:
    """Aggregate historical-data-quality across symbols (HistoricalDataQualityReport, P2A)."""
    qualities = list(quality_by_symbol.values())
    eligible = [q for q in qualities if q.is_eligible]
    rejected = [q for q in qualities if not q.is_eligible]
    with_gaps = [q.symbol for q in qualities if q.missing_1m_bars > 0]
    with_invalid = [q.symbol for q in qualities if q.invalid_ohlcv_rows > 0]
    return {
        "total_symbols_found": len(qualities),
        "eligible_symbols": len(eligible),
        "rejected_symbols": len(rejected),
        "selected_universe_size": min(len(eligible), 50),
        "date_range_start": start.isoformat() if start else None,
        "date_range_end": end.isoformat() if end else None,
        "symbols_with_gaps": sorted(with_gaps),
        "symbols_with_invalid_rows": sorted(with_invalid),
        "per_symbol": {s: q.to_dict() for s, q in quality_by_symbol.items()},
    }


def load_directory(
    directory: Path,
    symbols: Sequence[str],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, LoadResult]:
    """Load every requested symbol's 1m CSV from ``directory`` (missing files become ineligible).

    NOTE: this keeps EVERY symbol's full candle list alive at once. Fine for a small research
    window, but fatal for a multi-year x 50-symbol set (~100M Kline objects -> swap, hours). When
    only the per-symbol quality (and not the candles) is needed, use :func:`load_quality` instead.
    """
    out: dict[str, LoadResult] = {}
    for symbol in symbols:
        path = resolve_csv_path(directory, symbol)
        if path is None:
            out[symbol] = LoadResult(symbol, [], _failed_quality(symbol, "file_not_found"))
        else:
            out[symbol] = load_symbol_csv(path, symbol, start=start, end=end)
    return out


def load_quality(
    directory: Path,
    symbols: Sequence[str],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    on_symbol: Callable[[int, str], None] | None = None,
) -> dict[str, SymbolDataQuality]:
    """Per-symbol data quality WITHOUT retaining candles — bounded memory for huge datasets.

    Unlike :func:`load_directory` (which holds every symbol's candle list simultaneously), this
    loads ONE symbol at a time and drops its candles before the next, so peak memory is a single
    symbol rather than the whole universe. This is what DATA_VALIDATION / universe selection need
    (they only read ``.quality``); without it a multi-year, 50-symbol validation exhausts memory and
    runs for hours. ``on_symbol(index, symbol)`` is invoked after each symbol (1-based) so the
    caller can report progress and heartbeat (otherwise a long load looks like a hung worker).
    """
    out: dict[str, SymbolDataQuality] = {}
    for i, symbol in enumerate(symbols, start=1):
        path = resolve_csv_path(directory, symbol)
        if path is None:
            out[symbol] = _failed_quality(symbol, "file_not_found")
        else:
            # Only ``.quality`` is kept; the LoadResult (and its candle list) is released each loop.
            out[symbol] = load_symbol_csv(path, symbol, start=start, end=end).quality
        if on_symbol is not None:
            on_symbol(i, symbol)
    return out
