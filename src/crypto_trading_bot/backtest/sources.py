"""Candle source adapters for the backtester.

The backtester consumes domain :class:`Kline` objects. They can come from the
Phase 3 persistence layer (stored, deterministically replayable) or, when storage
is empty/unavailable, from a fixture file — a clean fallback that does **not** weaken
the Phase 3 design (same validated `Kline` type, same UTC/Decimal guarantees).
"""

from __future__ import annotations

import csv
import gzip
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from crypto_trading_bot.domain.market_data import (
    Exchange,
    Kline,
    Timeframe,
    utc_from_millis,
)

# Accepted CSV header aliases (case-insensitive) -> canonical field.
_CSV_ALIASES: dict[str, str] = {
    # timestamp
    "timestamp": "open_time",
    "time": "open_time",
    "open_time": "open_time",
    "opentime": "open_time",
    "start": "open_time",
    "start_at": "open_time",
    "starttime": "open_time",
    "datetime": "open_time",
    "date": "open_time",
    "ts": "open_time",
    "t": "open_time",
    # ohlcv
    "open": "open",
    "o": "open",
    "high": "high",
    "h": "high",
    "low": "low",
    "l": "low",
    "close": "close",
    "c": "close",
    "volume": "volume",
    "vol": "volume",
    "v": "volume",
    "base_volume": "volume",
    "turnover": "turnover",
    "quote_volume": "turnover",
    "amount": "turnover",
}
# Standard Bybit kline column order when a file has no recognizable header.
_CSV_POSITIONAL = ("open_time", "open", "high", "low", "close", "volume", "turnover")


def klines_from_repository(
    repository: Any,
    exchange: Exchange | str,
    symbol: str,
    timeframe: Timeframe | str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Kline]:
    """Load deterministically-ordered domain klines from a MarketKlineRepository."""
    return list(repository.get_range_domain(exchange, symbol, timeframe, start=start, end=end))


def _parse_open_time(value: Any) -> datetime:
    if isinstance(value, int):
        return utc_from_millis(value)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed
    raise ValueError(f"Unsupported open_time value: {value!r}")


def klines_from_dicts(rows: list[dict[str, Any]]) -> list[Kline]:
    """Build validated klines from plain dict rows (fixture path).

    Each row needs: ``exchange``, ``symbol``, ``timeframe``, ``open_time`` (epoch ms
    or ISO-8601), and ``open``/``high``/``low``/``close``/``volume``. Optional:
    ``close_time``, ``turnover``, ``source``.
    """
    klines: list[Kline] = []
    for row in rows:
        timeframe = Timeframe.from_string(str(row["timeframe"]))
        open_time = _parse_open_time(row["open_time"])
        if "close_time" in row and row["close_time"] is not None:
            close_time = _parse_open_time(row["close_time"])
        else:
            close_time = utc_from_millis(int(open_time.timestamp() * 1000) + timeframe.milliseconds)
        klines.append(
            Kline(
                exchange=Exchange(str(row.get("exchange", "bybit"))),
                symbol=str(row["symbol"]),
                timeframe=timeframe,
                open_time=open_time,
                close_time=close_time,
                open=Decimal(str(row["open"])),
                high=Decimal(str(row["high"])),
                low=Decimal(str(row["low"])),
                close=Decimal(str(row["close"])),
                volume=Decimal(str(row["volume"])),
                turnover=(
                    Decimal(str(row["turnover"])) if row.get("turnover") is not None else None
                ),
                source=row.get("source"),
            )
        )
    return klines


def load_klines_from_json(path: str | Path) -> list[Kline]:
    """Load klines from a JSON file containing a list of rows (see klines_from_dicts)."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, list):
        raise ValueError("Fixture JSON must be a list of kline rows")
    return klines_from_dicts(data)


def _csv_timestamp_to_ms(raw: str) -> int:
    """Normalize a CSV timestamp to epoch milliseconds (epoch s/ms/µs or ISO-8601)."""
    text = raw.strip()
    if not text:
        raise ValueError("empty timestamp")
    # Pure number (optionally one decimal point) -> epoch in s / ms / µs.
    if text.replace(".", "", 1).isdigit():
        value = float(text)
        if value >= 1e14:  # microseconds
            return int(value / 1000)
        if value >= 1e12:  # milliseconds
            return int(value)
        if value >= 1e9:  # seconds
            return int(value * 1000)
        raise ValueError(f"timestamp too small to be an epoch: {raw!r}")
    # Otherwise an ISO-8601 datetime (assume UTC if naive).
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _looks_like_header(cells: list[str]) -> bool:
    # A header if any cell is a known alias, or the first cell isn't a bare number
    # (a data row always starts with a numeric/ISO timestamp).
    if any(cell.strip().lower() in _CSV_ALIASES for cell in cells):
        return True
    first = cells[0].strip()
    return bool(first) and not _is_number(first)


# Keyword fallbacks for headers whose names aren't exact aliases (e.g. ``start_time_ms``,
# ``volume_base``, ``turnover_quote``). Each picks the first still-unmapped matching column.
def _matches(field: str, name: str) -> bool:
    if field == "open_time":
        return ("time" in name or name.startswith("start") or "timestamp" in name) and not (
            "close" in name or name.endswith("end")
        )
    if field == "turnover":
        return "turnover" in name or "quote" in name or "amount" in name
    if field == "volume":
        return "vol" in name
    return name.startswith(field)  # open/high/low/close (e.g. open_price)


def _csv_column_map(header: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    used: set[int] = set()
    # 1) exact alias match (preferred)
    for i, cell in enumerate(header):
        field = _CSV_ALIASES.get(cell.strip().lower())
        if field is not None and field not in mapping:
            mapping[field] = i
            used.add(i)
    # 2) keyword fallback for any field still unmapped
    for field in ("open_time", "open", "high", "low", "close", "volume", "turnover"):
        if field in mapping:
            continue
        for i, cell in enumerate(header):
            if i not in used and _matches(field, cell.strip().lower()):
                mapping[field] = i
                used.add(i)
                break
    return mapping


def load_klines_from_csv(
    paths: str | Path | Iterable[str | Path],
    *,
    symbol: str,
    timeframe: Timeframe | str,
    exchange: Exchange | str = "bybit",
) -> list[Kline]:
    """Load klines from one or more OHLCV CSV files (e.g. Bybit history exports).

    A raw OHLCV CSV carries no symbol/timeframe, so they are supplied here. The parser:

    * reads each file (``.gz`` supported), sniffing a header row by known column aliases
      (``timestamp``/``time``/``open_time``/``start``…, ``open``/``high``/``low``/``close``/
      ``volume``/``turnover``); files with no header fall back to the standard Bybit kline
      column order ``open_time,open,high,low,close,volume[,turnover]``;
    * normalizes timestamps from epoch seconds / milliseconds / microseconds or ISO-8601;
    * concatenates all files, **deduplicates** by open time, and returns them strictly
      **time-ordered** (so the backtester's chronological invariant holds regardless of the
      file order or newest-first vs oldest-first dumps).
    """
    if isinstance(paths, str | Path):
        paths = [paths]
    rows_by_ms: dict[int, dict[str, Any]] = {}
    tf = Timeframe.from_string(str(timeframe))

    for path in paths:
        p = Path(path)
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            mapping: dict[str, int] | None = None
            for line_no, cells in enumerate(reader, start=1):
                if not cells or all(not c.strip() for c in cells):
                    continue
                if mapping is None:
                    if _looks_like_header(cells):
                        mapping = _csv_column_map(cells)
                        missing = [f for f in ("open", "high", "low", "close") if f not in mapping]
                        if "open_time" not in mapping or missing:
                            raise ValueError(f"{p}: header missing required columns {missing}")
                        continue
                    mapping = {f: i for i, f in enumerate(_CSV_POSITIONAL)}  # positional
                try:
                    ts_ms = _csv_timestamp_to_ms(cells[mapping["open_time"]])
                    row: dict[str, Any] = {
                        "exchange": str(exchange),
                        "symbol": symbol,
                        "timeframe": tf.value,
                        "open_time": ts_ms,
                        "open": cells[mapping["open"]],
                        "high": cells[mapping["high"]],
                        "low": cells[mapping["low"]],
                        "close": cells[mapping["close"]],
                        "volume": cells[mapping["volume"]] if "volume" in mapping else "0",
                    }
                    if "turnover" in mapping and mapping["turnover"] < len(cells):
                        turn = cells[mapping["turnover"]].strip()
                        row["turnover"] = turn or None
                    # Validate numerics early for a clear error location.
                    for key in ("open", "high", "low", "close", "volume"):
                        Decimal(str(row[key]))
                except (IndexError, KeyError, ValueError, InvalidOperation) as exc:
                    raise ValueError(f"{p}:{line_no}: malformed row {cells!r}: {exc}") from exc
                rows_by_ms[ts_ms] = row

    ordered = [rows_by_ms[ms] for ms in sorted(rows_by_ms)]
    return klines_from_dicts(ordered)
