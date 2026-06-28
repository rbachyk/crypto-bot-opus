"""DATA_VALIDATION / UNIVERSE_SELECTION stream per symbol: bounded memory + per-symbol heartbeat.

Regression for the multi-year hang: loading all 50 symbols' candle lists at once swapped for hours
and never heartbeated, so the worker showed "running but not detected". These steps now load one
symbol at a time and report progress per symbol.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.steps import (
    Progress,
    StepContext,
    step_data_validation,
    step_multi_timeframe_build,
    step_universe_selection,
)
from crypto_trading_bot.research.workflow import new_run

pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


class _RecordingProgress(Progress):
    """A Progress that records every (pct, message) so we can assert per-symbol heartbeats."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []
        super().__init__(on_update=lambda pct, msg: self.calls.append((pct, msg)))


def _setup(tmp_path: Path, symbols: list[str], *, bars: int = 2000) -> tuple[object, StepContext]:
    hist = tmp_path / "hist"
    hist.mkdir()
    for s in symbols:
        acq._write_csv(hist / acq.historical_filename(s), acq.synthetic_1m(s, bars, 0.0003, _T0))
    run = new_run("r", datetime.now(UTC), input_data_path=str(hist), universe_size=len(symbols))
    run.selected_symbols = symbols
    ctx = StepContext(artifacts_dir=tmp_path / "runs", historical_dir=hist)
    return run, ctx


def test_data_validation_heartbeats_once_per_symbol(tmp_path: Path) -> None:
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"]
    run, ctx = _setup(tmp_path, symbols)
    prog = _RecordingProgress()
    result = step_data_validation(run, ctx, prog)
    assert result.passed is True
    assert result.summary["eligible_symbols"] == len(symbols)
    # A per-symbol "validating <SYM> (i/n)" heartbeat for every symbol (not one giant silent load).
    validating = [m for _, m in prog.calls if m.startswith("validating ")]
    assert len(validating) == len(symbols)
    for i, s in enumerate(symbols, start=1):
        assert f"validating {s} ({i}/{len(symbols)})" in validating


def test_multi_timeframe_build_streams_per_symbol(tmp_path: Path) -> None:
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    run, ctx = _setup(tmp_path, symbols, bars=9000)  # enough 1m for 5m/15m/1h/4h warmup
    prog = _RecordingProgress()
    result = step_multi_timeframe_build(run, ctx, prog)
    assert result.passed is True
    assert result.summary["symbols_built"] == len(symbols)
    # Per-symbol "building <SYM> (i/n)" heartbeats (bounded memory, not one all-symbols build).
    building = [m for _, m in prog.calls if m.startswith("building ")]
    assert len(building) == len(symbols)
    for i, s in enumerate(symbols, start=1):
        assert f"building {s} ({i}/{len(symbols)})" in building


def test_universe_selection_streams_and_builds_versioned(tmp_path: Path) -> None:
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    run, ctx = _setup(tmp_path, symbols)
    prog = _RecordingProgress()
    result = step_universe_selection(run, ctx, prog)
    assert result.passed is True
    assert result.summary["selected_universe_size"] == len(symbols)
    # Per-symbol "loading <SYM> (i/n)" heartbeats, and the versioned universe is still built.
    for i, s in enumerate(symbols, start=1):
        assert any(f"loading {s} ({i}/{len(symbols)})" == m for _, m in prog.calls)
    assert set(result.artifacts) >= {"universe_50", "universe_50_versioned", "universe_gate_report"}
