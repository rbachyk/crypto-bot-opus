"""Memory-bounded streaming replay for CANDIDATE_GENERATION: windowed reader, chunk plan, e2e.

The cross-sectional replay is processed in contiguous time chunks (per-symbol rolling buffers) so a
multi-year x 50-symbol run never holds all candles at once. These tests lock in: the windowed reader
streams each CSV once with the right overlap; the chunk plan partitions the run; and a real
multi-chunk generation produces one complete, de-duplicated candidate dataset.
"""

from __future__ import annotations

import csv as _csv
import json as _json
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.steps import (
    Progress,
    StepContext,
    _plan_chunks,
    _WindowedUniverse,
    step_candidate_generation,
)
from crypto_trading_bot.research.workflow import new_run

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


# --- windowed reader ---------------------------------------------------------


def test_windowed_universe_streams_with_overlap_and_front_trim(tmp_path: Path) -> None:
    acq._write_csv(tmp_path / "AAAUSDT_1m.csv", acq.synthetic_1m("AAAUSDT", 100, 0.0, _T0))
    u = _WindowedUniverse(tmp_path, ["AAAUSDT"])
    w1 = [k.open_time for k in u.load(_T0, _T0 + timedelta(minutes=49))["AAAUSDT"]]
    # Second window OVERLAPS the first by 10 bars (warmup tail) then extends to the end.
    w2 = [k.open_time for k in u.load(_T0 + timedelta(minutes=40), _T0 + timedelta(minutes=99))[
        "AAAUSDT"
    ]]
    assert len(w1) == 50 and w1[0] == _T0 and w1[-1] == _T0 + timedelta(minutes=49)
    assert w2[0] == _T0 + timedelta(minutes=40)  # front-trimmed to the new load_start
    assert w2[-1] == _T0 + timedelta(minutes=99) and len(w2) == 60  # overlap (10) + new (50)
    # Together the windows cover every candle exactly (union of 0..99).
    assert set(w1) | set(w2) == {_T0 + timedelta(minutes=i) for i in range(100)}


# --- chunk plan --------------------------------------------------------------


def _run(days: int) -> object:
    end = (_T0 + timedelta(days=days)).date().isoformat()
    return new_run("r", datetime.now(UTC), start_date="2024-01-01", end_date=end, universe_size=3)


def test_plan_chunks_single_full_chunk_when_small_or_undated() -> None:
    ctx = StepContext(artifacts_dir=Path("."), candidate_chunk_days=180)
    assert _plan_chunks(_run(5), ctx)[0].full  # 5-day window fits in one 180-day chunk
    undated = new_run("r", datetime.now(UTC), universe_size=3)
    assert _plan_chunks(undated, StepContext(artifacts_dir=Path(".")))[0].full


def test_plan_chunks_partitions_the_window_contiguously() -> None:
    ctx = StepContext(artifacts_dir=Path("."), candidate_chunk_days=2)
    chunks = _plan_chunks(_run(6), ctx)  # 6-day window, 2-day chunks
    assert len(chunks) >= 3 and not any(c.full for c in chunks)
    # The active windows partition [start, end]: start at the window start, contiguous, end at end.
    assert chunks[0].active_start == _T0
    assert chunks[-1].active_end == _T0 + timedelta(days=6)
    for a, b in pairwise(chunks):
        assert b.active_start == a.active_end + timedelta(minutes=1)  # contiguous, no gap/overlap
    # Each chunk's load window overlaps its neighbours (warmup + forward tails).
    assert chunks[1].load_start < chunks[0].active_end  # warmup reaches into the prior chunk
    assert chunks[0].load_end > chunks[1].active_start   # forward reaches into the next chunk


# --- end-to-end multi-chunk generation ---------------------------------------


def _setup(tmp_path: Path, symbols: list[str], days: int) -> tuple[object, StepContext]:
    hist = tmp_path / "hist"
    hist.mkdir()
    for s in symbols:
        acq._write_csv(
            hist / acq.historical_filename(s), acq.synthetic_1m(s, days * 1440, 0.0004, _T0)
        )
    end = (_T0 + timedelta(days=days)).date().isoformat()
    run = new_run(
        "r", datetime.now(UTC), input_data_path=str(hist),
        start_date="2024-01-01", end_date=end, universe_size=len(symbols),
    )
    run.selected_symbols = symbols  # type: ignore[attr-defined]
    ctx = StepContext(artifacts_dir=tmp_path / "runs", historical_dir=hist, candidate_chunk_days=2)
    return run, ctx


def test_chunked_generation_produces_one_complete_deduped_dataset(tmp_path: Path) -> None:
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    run, ctx = _setup(tmp_path, symbols, days=8)  # 8 days / 2-day chunks -> 4 chunks
    result = step_candidate_generation(run, ctx, Progress())
    assert result.passed is True

    run_dir = tmp_path / "runs" / "r"
    rows = list(_csv.DictReader((run_dir / "candidate_events.csv").open()))
    assert len(rows) > 50  # a real (multi-chunk) generation produced candidates
    # No decision time was processed twice: candidate_ids are unique across the whole run.
    ids = [r["candidate_id"] for r in rows]
    assert len(ids) == len(set(ids))
    # Every candidate's decision time is inside the run's active window (chunks partition it, the
    # warmup/forward overlap candidates are dropped, never emitted into the final dataset).
    for r in rows:
        ts = datetime.fromisoformat(r["timestamp"])
        assert _T0 <= ts <= _T0 + timedelta(days=8)
    # Most candidates are independently labelled (the unbiased dataset), like the single-chunk path.
    labelled = [r for r in rows if (r.get("outcome_R") or "") != ""]
    assert len(labelled) >= 0.8 * len(rows)
    # Backtest trade-metrics report is still produced over the accumulated dataset.
    tm = _json.loads((run_dir / "trade_metrics_report.json").read_text())
    assert "executed" in tm and "passing" in tm
