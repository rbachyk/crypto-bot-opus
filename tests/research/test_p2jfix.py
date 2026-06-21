"""P2J-fix: strict 50-symbol gate, download date-range, create-before-data, demo lock.

required = run.universe_size (== 50 in production). A 3-symbol selected universe must fail every
downstream step. HISTORICAL_DOWNLOAD requires an explicit >= 30-day range. A workflow can be created
before data/historical exists (the acquisition steps populate it). Offline; no private Bybit calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from tests.conftest import alembic_config

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.research import acquisition as acq
from crypto_trading_bot.research.service import ResearchWorkflowService
from crypto_trading_bot.research.steps import (
    Progress,
    StepContext,
    dry_run_candidate_generation,
    step_candidate_generation,
    step_data_validation,
    step_historical_download,
    step_multi_timeframe_build,
    step_universe_selection,
)
from crypto_trading_bot.research.validation import WorkflowInputError
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep, new_run

W = WorkflowStep
pytestmark = pytest.mark.unit
_T0 = datetime(2024, 1, 1, tzinfo=UTC)
_WARM = 7300


def _write(data_dir: Path, symbol: str, bars: int = _WARM) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    klines = acq.synthetic_1m(symbol, bars, 0.0002, _T0)
    acq._write_csv(data_dir / acq.historical_filename(symbol), klines)


def _ctx(tmp_path: Path) -> StepContext:
    return StepContext(
        artifacts_dir=tmp_path / "runs", historical_dir=tmp_path / "historical",
        min_download_days=30, allow_synthetic_download=True,
    )


def _run50_with_3_selected(data_dir: Path) -> object:
    # A real run targets 50 symbols, but only 3 are selected -> must fail downstream.
    run = new_run("r", datetime.now(UTC), input_data_path=str(data_dir), universe_size=50)
    run.selected_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    return run


# --- strict 50 gate: 3 selected fails every downstream step ------------------


def test_data_validation_fails_with_3_of_50(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        _write(data, s)
    result = step_data_validation(_run50_with_3_selected(data), _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "selected_symbols_not_50"


def test_universe_selection_fails_with_3_of_50(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        _write(data, s)
    result = step_universe_selection(_run50_with_3_selected(data), _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "selected_symbols_not_50"


def test_multi_timeframe_fails_with_3_of_50(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        _write(data, s)
    result = step_multi_timeframe_build(_run50_with_3_selected(data), _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "selected_symbols_not_50"


def test_candidate_generation_fails_with_3_of_50(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        _write(data, s)
    result = step_candidate_generation(_run50_with_3_selected(data), _ctx(tmp_path), Progress())
    assert result.passed is False and result.error == "selected_symbols_not_50"


def test_dry_run_blocked_with_3_of_50(tmp_path: Path) -> None:
    data = tmp_path / "historical"
    for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        _write(data, s)
    est = dry_run_candidate_generation(_run50_with_3_selected(data), _ctx(tmp_path))
    assert est["blocked"] == "selected_symbols_not_50"


# --- HISTORICAL_DOWNLOAD date-range requirement ------------------------------


def _seed_selection(ctx: StepContext, run: object) -> None:
    (ctx.artifacts_dir / run.run_id).mkdir(parents=True, exist_ok=True)  # type: ignore[attr-defined]
    (ctx.artifacts_dir / run.run_id / "selected_symbols_50.json").write_text(  # type: ignore[attr-defined]
        '{"selected": ["BTCUSDT", "ETHUSDT"]}'
    )


def test_download_fails_without_dates(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    run = new_run("r", datetime.now(UTC))  # no start/end
    _seed_selection(ctx, run)
    result = step_historical_download(run, ctx, Progress())
    assert result.passed is False and result.error == "date_range_required"


def test_download_fails_when_range_below_30_days(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    run = new_run("r", datetime.now(UTC), start_date="2024-01-01", end_date="2024-01-10")  # 9 days
    _seed_selection(ctx, run)
    result = step_historical_download(run, ctx, Progress())
    assert result.passed is False and result.error == "date_range_less_than_30_days"


def test_download_passes_with_30plus_day_range(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    run = new_run("r", datetime.now(UTC), start_date="2024-01-01", end_date="2024-02-20")  # 50 days
    _seed_selection(ctx, run)
    result = step_historical_download(run, ctx, Progress())
    assert result.passed is True


# --- workflow can be created before data/historical exists -------------------


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[ResearchWorkflowService]:
    url = f"sqlite:///{tmp_path / 'p2jfix.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    missing = tmp_path / "historical"  # deliberately NOT created
    ctx = StepContext(
        artifacts_dir=tmp_path / "runs", historical_dir=missing, synthetic_bars=1500,
        min_download_days=1, allow_synthetic_download=True,
    )
    try:
        yield ResearchWorkflowService(
            db, artifacts_dir=tmp_path / "runs", context=ctx, inline_jobs=True,
            required_universe_size=2, historical_root=missing,
        )
    finally:
        db.dispose()


def test_workflow_can_be_created_before_data_historical_exists(
    service: ResearchWorkflowService,
) -> None:
    assert not service.historical_root.exists()
    run = service.create_run(input_data_path=str(service.historical_root))
    assert run.run_id  # created despite the folder not existing yet
    # The acquisition download then creates the folder.
    service.set_params(run.run_id, start_date="2024-01-01", end_date="2024-02-20")
    for step in (W.symbol_discovery, W.symbol_selection, W.historical_download):
        service.enqueue_step(run.run_id, step)
        service.executor.drain()
    assert service.get(run.run_id).steps[W.historical_download].status == StepStatus.passed
    assert service.historical_root.exists()


def test_create_does_not_require_arbitrary_path_to_exist_but_blocks_outside_root(
    service: ResearchWorkflowService, tmp_path: Path
) -> None:
    # Under the allowed root but non-existent -> OK.
    sub = service.historical_root / "sub"
    service.create_run(input_data_path=str(sub))
    # Outside the allowed root -> still rejected.
    with pytest.raises(WorkflowInputError):
        service.create_run(input_data_path=str(tmp_path / "elsewhere"))


# --- demo stays locked -------------------------------------------------------


def test_demo_gate_locked_and_not_wired_to_canonical_engine() -> None:
    import crypto_trading_bot.execution.demo_runner as demo
    from crypto_trading_bot.research.workflow import IMPLEMENTED_STEPS

    assert WorkflowStep.demo_gate not in IMPLEMENTED_STEPS
    assert WorkflowStep.mainnet_gate not in IMPLEMENTED_STEPS
    src = Path(demo.__file__).read_text()  # type: ignore[arg-type]
    assert "alpha.generator" not in src and "PortfolioPaperRunner" not in src
