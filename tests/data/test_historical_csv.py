"""Historical 1m CSV ingestion: filenames, timestamp formats, validation, quality metrics."""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from crypto_trading_bot.data.historical_csv import (
    aggregate_quality,
    load_directory,
    load_quality,
    load_symbol_csv,
    parse_timestamp,
    resolve_csv_path,
)

_T0 = datetime(2024, 1, 1, tzinfo=UTC)
pytestmark = pytest.mark.unit


def _write_csv(
    path: Path, n: int, *, ts_mode: str = "ms", header_ts: str = "timestamp",
    dup_at: int | None = None, invalid_at: int | None = None, with_turnover: bool = True,
) -> None:
    cols = [header_ts, "open", "high", "low", "close", "volume"]
    if with_turnover:
        cols.append("turnover")
    rows = []
    for i in range(n):
        t = _T0 + timedelta(minutes=i)
        if ts_mode == "ms":
            ts: object = int(t.timestamp() * 1000)
        elif ts_mode == "s":
            ts = int(t.timestamp())
        else:
            ts = t.isoformat()
        o, h, low, c = 100, 100.5, 99.5, 100.2
        if invalid_at is not None and i == invalid_at:
            h, low = 99, 101  # high < low -> invalid
        row = [ts, o, h, low, c, 1] + ([100] if with_turnover else [])
        rows.append(row)
        if dup_at is not None and i == dup_at:
            rows.append(list(row))  # duplicate timestamp
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(rows)


# --- streaming quality load (bounded memory) ---------------------------------


def test_load_quality_streams_per_symbol_without_candles(tmp_path: Path) -> None:
    # load_quality returns per-symbol quality (not LoadResults/candles) and invokes on_symbol once
    # per symbol so the caller can heartbeat — the fix for the multi-year DATA_VALIDATION hang.
    _write_csv(tmp_path / "AAAUSDT_1m.csv", 1500)
    _write_csv(tmp_path / "BBBUSDT_1m.csv", 1500)
    seen: list[tuple[int, str]] = []
    quality = load_quality(
        tmp_path, ["AAAUSDT", "BBBUSDT", "GONEUSDT"], on_symbol=lambda i, s: seen.append((i, s))
    )
    assert set(quality) == {"AAAUSDT", "BBBUSDT", "GONEUSDT"}
    assert quality["AAAUSDT"].is_eligible and quality["AAAUSDT"].total_1m_bars == 1500
    assert quality["GONEUSDT"].is_eligible is False  # missing file -> ineligible, not a crash
    assert seen == [(1, "AAAUSDT"), (2, "BBBUSDT"), (3, "GONEUSDT")]  # per-symbol heartbeat


def test_load_quality_matches_load_directory_quality(tmp_path: Path) -> None:
    # The streaming path must produce the SAME per-symbol quality as load_directory (just without
    # holding the candles), so DATA_VALIDATION/universe selection are unchanged in behaviour.
    _write_csv(tmp_path / "AAAUSDT_1m.csv", 1500)
    full = load_directory(tmp_path, ["AAAUSDT"])["AAAUSDT"].quality
    streamed = load_quality(tmp_path, ["AAAUSDT"])["AAAUSDT"]
    assert streamed.to_dict() == full.to_dict()


# --- filename resolution -----------------------------------------------------


@pytest.mark.parametrize("name", ["AAAUSDT_1m.csv", "AAAUSDT-1m.csv", "AAAUSDT.csv"])
def test_loader_accepts_each_filename_pattern(tmp_path: Path, name: str) -> None:
    _write_csv(tmp_path / name, 1500)
    path = resolve_csv_path(tmp_path, "AAAUSDT")
    assert path is not None and path.name == name
    result = load_symbol_csv(path, "AAAUSDT")
    assert result.quality.is_eligible and result.quality.total_1m_bars == 1500


def test_data_starting_after_requested_start_still_covers_range(tmp_path: Path) -> None:
    # A symbol whose first candle is LATER than the requested start (it listed mid-window, or its
    # 1m history begins after its launchTime metadata - e.g. XMRUSDT) must still be range-eligible
    # as long as it is internally complete and reaches the requested end. The backtest activates it
    # when its data begins (CLAUDE.md §8 dynamic activation).
    _write_csv(tmp_path / "LATEUSDT_1m.csv", 1500)  # data spans _T0 .. _T0+1499m
    requested_start = _T0 - timedelta(days=30)  # well before the first candle
    requested_end = _T0 + timedelta(minutes=1499)  # the last candle
    result = load_symbol_csv(
        tmp_path / "LATEUSDT_1m.csv", "LATEUSDT", start=requested_start, end=requested_end
    )
    q = result.quality
    assert q.sufficient_for_requested_range is True
    assert q.is_eligible is True and q.rejection_reason is None
    assert len(result.candles) == 1500  # candles are returned for downstream use


def test_data_ending_before_requested_end_is_insufficient(tmp_path: Path) -> None:
    # The END is still strict: data must extend through the requested end (a delisted/stale symbol
    # missing recent data is not range-sufficient).
    _write_csv(tmp_path / "STALEUSDT_1m.csv", 1500)
    requested_end = _T0 + timedelta(days=30)  # far beyond the last candle
    result = load_symbol_csv(
        tmp_path / "STALEUSDT_1m.csv", "STALEUSDT", start=_T0, end=requested_end
    )
    assert result.quality.sufficient_for_requested_range is False
    assert result.quality.rejection_reason == "insufficient_range"


# --- timestamp parsing -------------------------------------------------------


def test_timestamp_parser_handles_milliseconds_unix() -> None:
    assert parse_timestamp("1704067200000") == _T0


def test_timestamp_parser_handles_seconds_unix() -> None:
    assert parse_timestamp("1704067200") == _T0


def test_timestamp_parser_handles_iso_datetime() -> None:
    assert parse_timestamp("2024-01-01T00:00:00Z") == _T0
    assert parse_timestamp("2024-01-01 00:00:00+00:00") == _T0


# --- validation --------------------------------------------------------------


def test_invalid_ohlcv_rows_reject_symbol(tmp_path: Path) -> None:
    _write_csv(tmp_path / "BADUSDT_1m.csv", 1500, invalid_at=10)
    result = load_symbol_csv(tmp_path / "BADUSDT_1m.csv", "BADUSDT")
    assert not result.quality.is_eligible
    assert result.quality.rejection_reason == "invalid_ohlcv_rows"
    assert result.quality.invalid_ohlcv_rows == 1


def test_duplicate_timestamps_reject_and_are_reported(tmp_path: Path) -> None:
    _write_csv(tmp_path / "DUPUSDT_1m.csv", 1500, dup_at=10)
    result = load_symbol_csv(tmp_path / "DUPUSDT_1m.csv", "DUPUSDT")
    assert not result.quality.is_eligible
    assert result.quality.rejection_reason == "duplicate_timestamps"
    assert result.quality.duplicate_timestamps >= 1


def test_missing_bars_are_counted(tmp_path: Path) -> None:
    # Write 1500 minutes but drop minute 100 -> one missing bar.
    path = tmp_path / "GAPUSDT_1m.csv"
    cols = ["timestamp", "open", "high", "low", "close", "volume"]
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for i in range(1500):
            if i == 100:
                continue
            ts = int((_T0 + timedelta(minutes=i)).timestamp() * 1000)
            w.writerow([ts, 100, 100.5, 99.5, 100.2, 1])
    result = load_symbol_csv(path, "GAPUSDT")
    assert result.quality.missing_1m_bars == 1
    assert result.quality.expected_1m_bars == 1500
    assert result.quality.total_1m_bars == 1499


# --- aggregate quality -------------------------------------------------------


def test_historical_quality_report_contains_per_symbol_metrics(tmp_path: Path) -> None:
    _write_csv(tmp_path / "AUSDT_1m.csv", 1500)
    _write_csv(tmp_path / "BUSDT_1m.csv", 100)  # too short -> insufficient_history
    results = load_directory(tmp_path, ["AUSDT", "BUSDT", "MISSINGUSDT"])
    report = aggregate_quality({s: r.quality for s, r in results.items()})
    assert report["total_symbols_found"] == 3
    assert report["eligible_symbols"] == 1
    assert report["rejected_symbols"] == 2
    per = report["per_symbol"]
    assert per["AUSDT"]["is_eligible"] is True
    assert per["BUSDT"]["rejection_reason"] == "insufficient_history"
    assert per["MISSINGUSDT"]["rejection_reason"] == "file_not_found"
