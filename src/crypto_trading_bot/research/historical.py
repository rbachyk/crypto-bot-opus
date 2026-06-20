"""Fast historical-CSV discovery and date-coverage preview for the dashboard (P2E).

Before a real 50-symbol run, the dashboard needs to answer two questions cheaply, without loading
gigabytes: *what local CSVs do I have?* (discovery) and *can I build a 50-symbol universe for this
date range?* (coverage). Both **sample** each file - header + a few rows from the start and the
end - and estimate the rest from the byte size. No file is read in full; no exchange call is made.

Only files under the allowed root (``data/historical``) are ever touched - the caller passes an
already-resolved root and we never follow paths outside it.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from crypto_trading_bot.data.historical_csv import parse_timestamp

REQUIRED_COLUMNS = ("open", "high", "low", "close", "volume")
_TIMESTAMP_KEYS = ("timestamp", "open_time", "time", "open time")
_SAMPLE_ROWS = 5
_TAIL_BYTES = 8192
MIN_ELIGIBLE_SYMBOLS = 50
MIN_ML_DAYS = 30


@dataclass
class SymbolFile:
    symbol: str
    filename: str
    rows_sampled: int
    first_timestamp: str | None
    last_timestamp: str | None
    detected_columns: list[str]
    has_required_columns: bool
    timestamp_format: str | None
    estimated_total_rows: int
    file_size_bytes: int
    initial_validation_status: str  # "ok" | "invalid"
    initial_validation_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "filename": self.filename,
            "rows_sampled": self.rows_sampled,
            "first_timestamp": self.first_timestamp,
            "last_timestamp": self.last_timestamp,
            "detected_columns": self.detected_columns,
            "has_required_columns": self.has_required_columns,
            "timestamp_format": self.timestamp_format,
            "estimated_total_rows": self.estimated_total_rows,
            "file_size_bytes": self.file_size_bytes,
            "initial_validation_status": self.initial_validation_status,
            "initial_validation_reason": self.initial_validation_reason,
        }


def _symbol_from_filename(name: str) -> str | None:
    stem = name[:-4] if name.lower().endswith(".csv") else name
    for suffix in ("_1m", "-1m"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    stem = stem.upper()
    if not stem or not stem.isalnum():
        return None
    return stem


def _timestamp_format(raw: str) -> str:
    raw = raw.strip()
    if raw.lstrip("-").isdigit():
        return "epoch_ms" if int(raw) >= 1_000_000_000_000 else "epoch_s"
    return "iso8601"


def _read_first_rows(fh: Any, n: int) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(fh)
    header = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
    rows: list[dict[str, str]] = []
    for i, row in enumerate(reader):
        if i >= n:
            break
        rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in row.items()})
    return header, rows


def _ts_from_row(row: dict[str, str]) -> str | None:
    for key in _TIMESTAMP_KEYS:
        if row.get(key):
            return row[key]
    return None


def _tail_last_timestamp(path: Path, header: list[str], size: int) -> str | None:
    """Read only the final chunk and parse the last data row's timestamp (no full load)."""
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, size - _TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = [ln for ln in tail.splitlines() if ln.strip()]
    ts_idx = next((i for i, h in enumerate(header) if h in _TIMESTAMP_KEYS), 0)
    for line in reversed(lines):
        cells = [c.strip() for c in line.split(",")]
        if ts_idx < len(cells) and cells[ts_idx] and cells[ts_idx].lower() not in _TIMESTAMP_KEYS:
            raw = cells[ts_idx]
            try:
                parse_timestamp(raw)
            except (ValueError, OverflowError):
                continue
            return raw
    return None


def discover_symbol_file(path: Path) -> SymbolFile:
    """Sample one CSV (header + first/last rows) into a :class:`SymbolFile` - fast, no full read."""
    name = path.name
    size = path.stat().st_size
    symbol = _symbol_from_filename(name)
    if symbol is None:
        return SymbolFile(
            symbol="", filename=name, rows_sampled=0, first_timestamp=None, last_timestamp=None,
            detected_columns=[], has_required_columns=False, timestamp_format=None,
            estimated_total_rows=0, file_size_bytes=size, initial_validation_status="invalid",
            initial_validation_reason="unrecognized_filename",
        )
    try:
        with path.open() as fh:
            header, rows = _read_first_rows(fh, _SAMPLE_ROWS)
    except OSError as exc:
        return SymbolFile(
            symbol=symbol, filename=name, rows_sampled=0, first_timestamp=None,
            last_timestamp=None, detected_columns=[], has_required_columns=False,
            timestamp_format=None, estimated_total_rows=0, file_size_bytes=size,
            initial_validation_status="invalid",
            initial_validation_reason=f"unreadable: {type(exc).__name__}",
        )
    has_ts = any(k in header for k in _TIMESTAMP_KEYS)
    has_required = has_ts and all(c in header for c in REQUIRED_COLUMNS)
    first_raw = _ts_from_row(rows[0]) if rows else None
    first_ts = _safe_iso(first_raw)
    last_raw = _tail_last_timestamp(path, header, size) if has_ts else None
    last_ts = _safe_iso(last_raw) or first_ts
    # Estimate total rows from average sampled line length (header excluded).
    avg_line = _avg_line_bytes(path)
    est_rows = max(0, int(size / avg_line) - 1) if avg_line else 0
    status = "ok" if has_required and first_ts is not None else "invalid"
    reason = None if status == "ok" else (
        "missing_required_columns" if not has_required else "unparseable_timestamp"
    )
    return SymbolFile(
        symbol=symbol, filename=name, rows_sampled=len(rows), first_timestamp=first_ts,
        last_timestamp=last_ts, detected_columns=header, has_required_columns=has_required,
        timestamp_format=_timestamp_format(first_raw) if first_raw else None,
        estimated_total_rows=est_rows, file_size_bytes=size,
        initial_validation_status=status, initial_validation_reason=reason,
    )


def _avg_line_bytes(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            chunk = fh.read(_TAIL_BYTES)
    except OSError:
        return 0
    lines = chunk.splitlines()
    if len(lines) < 2:
        return len(chunk) or 0
    return max(1, len(chunk) // len(lines))


def _safe_iso(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        return parse_timestamp(raw).isoformat()
    except (ValueError, OverflowError):
        return None


def discover(root: Path) -> dict[str, Any]:
    """Discover all CSVs under ``root`` (sampled). ``root`` must already be the allowed root."""
    files = sorted(root.glob("*.csv")) if root.is_dir() else []
    summaries = [discover_symbol_file(p) for p in files]
    valid = [s for s in summaries if s.initial_validation_status == "ok"]
    invalid = [s for s in summaries if s.initial_validation_status != "ok"]
    firsts = [s.first_timestamp for s in valid if s.first_timestamp]
    lasts = [s.last_timestamp for s in valid if s.last_timestamp]
    return {
        "allowed_root": str(root),
        "files_found": len(summaries),
        "symbols_found": sorted({s.symbol for s in valid}),
        "valid_symbol_files": len(valid),
        "invalid_files": [s.to_dict() for s in invalid],
        "detected_timeframes": ["1m"],
        "total_size_bytes": sum(s.file_size_bytes for s in summaries),
        "earliest_timestamp": min(firsts) if firsts else None,
        "latest_timestamp": max(lasts) if lasts else None,
        "per_symbol_summary": [s.to_dict() for s in valid],
    }


def _as_date(iso_ts: str | None) -> date | None:
    if not iso_ts:
        return None
    try:
        return datetime.fromisoformat(iso_ts).date()
    except ValueError:
        return None


def coverage(root: Path, *, start: str | None, end: str | None) -> dict[str, Any]:
    """Date-range coverage preview: can a 50-symbol universe be built for [start, end]?"""
    disc = discover(root)
    try:
        start_d = date.fromisoformat(start) if start else None
        end_d = date.fromisoformat(end) if end else None
    except ValueError:
        start_d = end_d = None
    days = (end_d - start_d).days if (start_d and end_d) else None

    available: list[str] = []
    partial: list[str] = []
    missing: list[str] = []
    invalid = [s["symbol"] for s in disc["invalid_files"] if s["symbol"]]
    for s in disc["per_symbol_summary"]:
        first = _as_date(s["first_timestamp"])
        last = _as_date(s["last_timestamp"])
        if start_d is None or end_d is None:
            available.append(s["symbol"])  # no range requested -> count as available
        elif first is None or last is None:
            missing.append(s["symbol"])
        elif first <= start_d and last >= end_d:
            available.append(s["symbol"])
        elif last < start_d or first > end_d:
            missing.append(s["symbol"])
        else:
            partial.append(s["symbol"])

    eligible_estimate = len(available)
    blockers: list[str] = []
    if eligible_estimate < MIN_ELIGIBLE_SYMBOLS:
        blockers.append(f"only_{eligible_estimate}_symbols_cover_range_need_{MIN_ELIGIBLE_SYMBOLS}")
    if days is not None and days < MIN_ML_DAYS:
        blockers.append(f"date_range_{days}d_below_ml_target_{MIN_ML_DAYS}d")
    if days is None:
        blockers.append("no_date_range_requested")
    return {
        "requested_start": start,
        "requested_end": end,
        "date_range_days": days,
        "symbols_available_for_range": sorted(available),
        "symbols_missing_for_range": sorted(missing),
        "symbols_with_partial_coverage": sorted(partial),
        "symbols_with_invalid_files": sorted(invalid),
        "eligible_symbols_estimate": eligible_estimate,
        "can_build_universe_50": eligible_estimate >= MIN_ELIGIBLE_SYMBOLS,
        "blockers": blockers,
    }
