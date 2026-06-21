"""P2I workflow data-source consistency + hard 50-symbol gates (regression for the eligible=3 bug).

A run that downloads/validates N symbols must not let DATA_VALIDATION / UNIVERSE_SELECTION /
MULTI_TIMEFRAME_BUILD / CANDIDATE_GENERATION silently proceed with fewer. Offline only; the
synthetic download path is allowed only behind an explicit flag.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config, run_acquisition_prereqs

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import (
    Progress,
    StepContext,
    effective_historical_data_path,
    step_candidate_generation,
    step_data_validation,
    step_historical_download,
    step_multi_timeframe_build,
    step_universe_selection,
)
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep, new_run

W = WorkflowStep
pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_WARM_BARS = 7300  # > 30 * 4h (7200 1m) so a symbol warms across 5m/15m/1h/4h


def _write(data_dir: Path, symbol: str, bars: int = _WARM_BARS) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    klines = acq.synthetic_1m(symbol, bars, 0.0002, _T0)
    acq._write_csv(data_dir / acq.historical_filename(symbol), klines)


def _ctx(tmp_path: Path) -> StepContext:
    return StepContext(
        artifacts_dir=tmp_path / "runs", historical_dir=tmp_path / "historical",
        download_universe_size=3, min_download_days=1, allow_synthetic_download=True,
    )


def _run(selected: list[str], data_dir: Path, *, universe_size: int | None = None) -> object:
    # By default the run's universe_size matches the selection, so the strict 50-symbol guard
    # passes and the eligibility / universe / warmup gates can be exercised on a small fixture.
    run = new_run(
        "r", datetime.now(UTC), input_data_path=str(data_dir),
        universe_size=universe_size if universe_size is not None else len(selected),
    )
    run.selected_symbols = list(selected)
    return run


# --- canonical data source ---------------------------------------------------


def test_effective_path_is_input_data_path_when_set(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    run = new_run("r", datetime.now(UTC), input_data_path="data/historical")
    assert effective_historical_data_path(run, ctx) == Path("data/historical")


def test_effective_path_is_none_before_download_validation(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    run = new_run("r", datetime.now(UTC))  # synthetic, nothing downloaded yet
    assert effective_historical_data_path(run, ctx) is None


# --- DATA_VALIDATION gate ----------------------------------------------------


def test_data_validation_fails_when_eligible_below_selected(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):  # only 3 real files...
        _write(data, s)
    run = _run([f"SYM{i:02d}USDT" for i in range(50)] + ["BTCUSDT"], data)  # ...but 50+ selected
    result = step_data_validation(run, _ctx(tmp_path), Progress())
    assert result.passed is False
    assert result.error == "eligible_symbols_below_50"
    assert result.summary["eligible_symbols"] < 50


def test_data_validation_passes_only_when_all_selected_eligible(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    selected = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    for s in selected:
        _write(data, s)
    result = step_data_validation(_run(selected, data), _ctx(tmp_path), Progress())
    assert result.passed is True
    assert result.summary["eligible_symbols"] == 3


def test_data_validation_does_not_use_synthetic_universe(tmp_path: Path) -> None:
    # No files written, but a non-empty selected universe -> must fail, never invent 3 synthetic.
    run = _run(["BTCUSDT", "ETHUSDT", "SOLUSDT"], tmp_path / "historical")
    result = step_data_validation(run, _ctx(tmp_path), Progress())
    assert result.passed is False
    assert result.summary["eligible_symbols"] == 0


# --- UNIVERSE_SELECTION gate -------------------------------------------------


def test_universe_selection_fails_below_required(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT"):  # only 2 eligible...
        _write(data, s)
    run = _run(["BTCUSDT", "ETHUSDT", "SOLUSDT"], data)  # ...3 required
    result = step_universe_selection(run, _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "selected_universe_size_below_50"


def test_universe_selection_passes_at_exactly_required(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    selected = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    for s in selected:
        _write(data, s)
    result = step_universe_selection(_run(selected, data), _ctx(tmp_path), Progress())
    assert result.passed is True
    assert result.summary["selected_universe_size"] == 3
    assert len(result.selected_symbols) == 3


# --- MULTI_TIMEFRAME / CANDIDATE gates ---------------------------------------


def test_multi_timeframe_fails_when_not_all_warmed(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    _write(data, "BTCUSDT", bars=_WARM_BARS)
    _write(data, "ETHUSDT", bars=_WARM_BARS)
    _write(data, "SOLUSDT", bars=500)  # too few bars to warm
    run = _run(["BTCUSDT", "ETHUSDT", "SOLUSDT"], data)
    result = step_multi_timeframe_build(run, _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "timeframe_warmup_below_50"


def test_multi_timeframe_passes_when_all_warmed(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    selected = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    for s in selected:
        _write(data, s)
    result = step_multi_timeframe_build(_run(selected, data), _ctx(tmp_path), Progress())
    assert result.passed is True and result.summary["warmed"] == 3


def test_candidate_generation_refuses_incomplete_universe(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    _write(data, "BTCUSDT")  # only 1 of 3 required
    run = _run(["BTCUSDT", "ETHUSDT", "SOLUSDT"], data)
    result = step_candidate_generation(run, _ctx(tmp_path), Progress())
    assert result.passed is False
    assert result.error == "candidate_generation_requires_50_symbols"


# --- synthetic-download gating -----------------------------------------------


def test_historical_download_without_client_fails_unless_allowed(tmp_path: Path) -> None:
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", historical_dir=tmp_path / "historical",
        download_universe_size=3, min_download_days=1, allow_synthetic_download=False,
    )
    # Dates present (>= 30 days) so the step reaches the client/synthetic decision.
    run = new_run("r", datetime.now(UTC), start_date="2024-01-01", end_date="2024-02-20")
    # Seed the selection artifact the step reads.
    (ctx.artifacts_dir / run.run_id).mkdir(parents=True, exist_ok=True)
    (ctx.artifacts_dir / run.run_id / "selected_symbols_50.json").write_text(
        '{"selected": ["BTCUSDT", "ETHUSDT", "SOLUSDT"]}'
    )
    result = step_historical_download(run, ctx, Progress())
    assert result.passed is False and result.error == "public_market_client_unavailable"
    # And with the dev flag set, the offline synthetic path is allowed.
    ctx.allow_synthetic_download = True
    ok = step_historical_download(run, ctx, Progress())
    assert ok.passed is True


# --- end-to-end coherence (service, offline) ---------------------------------


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2i.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    hist = tmp_path / "historical"
    hist.mkdir()
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", synthetic_bars=1500, historical_dir=hist,
        download_universe_size=3, min_download_days=1, allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True,
            required_universe_size=3, historical_root=hist,
        )
    finally:
        db.dispose()


def test_selected_symbols_populated_after_symbol_selection(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    service.enqueue_step(run.run_id, W.symbol_discovery)
    service.executor.drain()
    service.enqueue_step(run.run_id, W.symbol_selection)
    service.executor.drain()
    fresh = service.get(run.run_id)
    assert len(fresh.selected_symbols) == 3  # == download_universe_size


def test_downloaded_count_equals_data_validation_eligible(
    service: ResearchWorkflowService,
) -> None:
    run = service.create_run()
    run_acquisition_prereqs(service, run.run_id)
    service.enqueue_step(run.run_id, W.data_validation)
    service.executor.drain()
    fresh = service.get(run.run_id)
    assert fresh.steps[W.data_validation].status == StepStatus.passed
    assert fresh.steps[W.data_validation].summary["eligible_symbols"] == 3  # not synthetic 5/3


# --- dashboard UI (template) -------------------------------------------------


def _template() -> str:
    return Path(
        "src/crypto_trading_bot/dashboard/templates/index.html"
    ).read_text()


def test_dashboard_default_mode_is_historical_csv() -> None:
    html = _template()
    assert '<option value="historical_csv" selected>' in html
    assert "synthetic (dev/test only)" in html


def test_dashboard_job_status_has_separate_cancel_container() -> None:
    html = _template()
    # Cancel lives in its own flex action block, not appended inline to #wf-status text.
    assert 'class="wf-job-actions"' in html
    assert 'id="wf-job-cancel"' in html
    assert 'id="wf-job-msg"' in html
    assert ".wf-job-actions{flex-shrink:0" in html


def test_dashboard_summary_and_action_cells_are_bounded() -> None:
    html = _template()
    assert "td.wf-action{min-width:120px" in html
    assert "<colgroup>" in html  # explicit per-column widths so summary can't overlap artifacts
    assert "overflow-wrap:anywhere" in html
