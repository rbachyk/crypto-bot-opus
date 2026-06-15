"""CSV candle loader: flexible headers, timestamp units, dedupe, ordering, .gz."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from crypto_trading_bot.backtest.sources import load_klines_from_csv
from crypto_trading_bot.domain.market_data import Timeframe

_MS = 1_700_000_000_000  # a 2023 epoch-ms anchor
_MINUTE_MS = 60_000


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def test_header_csv_epoch_ms(tmp_path: Path) -> None:
    p = _write(
        tmp_path / "k.csv",
        "timestamp,open,high,low,close,volume,turnover\n"
        f"{_MS},100,101,99,100.5,10,1000\n"
        f"{_MS + _MINUTE_MS},100.5,102,100,101,12,1200\n",
    )
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert len(ks) == 2
    assert ks[0].symbol == "ETHUSDT" and ks[0].timeframe is Timeframe.m1
    assert str(ks[0].open) == "100" and str(ks[0].close) == "100.5"
    assert ks[0].turnover is not None
    assert ks[1].open_time > ks[0].open_time


def test_suffixed_header_names_via_keyword_fallback(tmp_path: Path) -> None:
    # Real export style: start_time_ms / volume_base / turnover_quote (not exact aliases).
    p = _write(
        tmp_path / "k.csv",
        "start_time_ms,open,high,low,close,volume_base,turnover_quote\n"
        f"{_MS},1850.35,1860.2,1850.05,1857.65,275.67,512098.3755\n",
    )
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert len(ks) == 1
    k = ks[0]
    assert str(k.open) == "1850.35" and str(k.close) == "1857.65"
    assert str(k.volume) == "275.67" and str(k.turnover) == "512098.3755"
    assert int(k.open_time.timestamp() * 1000) == _MS


def test_headerless_positional_bybit_order(tmp_path: Path) -> None:
    p = _write(
        tmp_path / "k.csv",
        f"{_MS},100,101,99,100.5,10,1000\n{_MS + _MINUTE_MS},100.5,102,100,101,12,1200\n",
    )
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert len(ks) == 2 and str(ks[1].close) == "101"


def test_epoch_seconds_are_scaled(tmp_path: Path) -> None:
    secs = _MS // 1000
    p = _write(tmp_path / "k.csv", f"time,open,high,low,close,volume\n{secs},100,101,99,100,5\n")
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert int(ks[0].open_time.timestamp() * 1000) == _MS


def test_iso_timestamps(tmp_path: Path) -> None:
    p = _write(
        tmp_path / "k.csv",
        "datetime,open,high,low,close,volume\n2023-01-01T00:00:00Z,100,101,99,100,5\n",
    )
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert ks[0].open_time.year == 2023


def test_gz_file_supported(tmp_path: Path) -> None:
    p = tmp_path / "k.csv.gz"
    with gzip.open(p, "wt") as f:
        f.write("timestamp,open,high,low,close,volume\n" f"{_MS},100,101,99,100,5\n")
    ks = load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
    assert len(ks) == 1


def test_dedupe_and_sort_handles_unordered_and_duplicates(tmp_path: Path) -> None:
    # Newest-first + a duplicate timestamp across two files.
    a = _write(
        tmp_path / "a.csv",
        "timestamp,open,high,low,close,volume\n"
        f"{_MS + _MINUTE_MS},2,2,2,2,1\n"
        f"{_MS},1,1,1,1,1\n",
    )
    b = _write(
        tmp_path / "b.csv",
        f"timestamp,open,high,low,close,volume\n{_MS},1,1,1,1,1\n",  # duplicate of a's first
    )
    ks = load_klines_from_csv([a, b], symbol="ETHUSDT", timeframe="1m")
    assert len(ks) == 2  # deduped
    assert ks[0].open_time < ks[1].open_time  # time-ordered


def test_malformed_row_raises_with_location(tmp_path: Path) -> None:
    p = _write(
        tmp_path / "k.csv",
        "timestamp,open,high,low,close,volume\n" f"{_MS},100,xxx,99,100,5\n",
    )
    with pytest.raises(ValueError, match=r"k\.csv:2"):
        load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")


def test_header_missing_required_columns_raises(tmp_path: Path) -> None:
    p = _write(tmp_path / "k.csv", "timestamp,open,volume\n" f"{_MS},100,5\n")
    with pytest.raises(ValueError, match="missing required columns"):
        load_klines_from_csv(p, symbol="ETHUSDT", timeframe="1m")
