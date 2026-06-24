"""Gate A backtest->paper (step_backtest_gate): real pass/fail on the R9 promotion evidence.

Passes only when the dataset is ready (gate_a_passed) AND the §14 performance + value-added evidence
passed (gate_a_performance_passed). It places no orders; it just records the promotion verdict.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crypto_trading_bot.research import workflow as wf
from crypto_trading_bot.research.steps import Progress, StepContext, step_backtest_gate
from crypto_trading_bot.research.workflow import StepStatus, WorkflowStep

pytestmark = pytest.mark.unit


def _run_with(gate_a_passed: bool):  # type: ignore[no-untyped-def]
    run = wf.new_run("r1", datetime.now(UTC))
    run.gate_results["gate_a_passed"] = gate_a_passed
    return run


def _write_report(ctx: StepContext, run_id: str, *, performance_passed: bool | None) -> None:
    run_dir = ctx.artifacts_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, object] = {}
    if performance_passed is not None:
        evidence = {"gate_a_performance_passed": performance_passed, "avg_R_labeled_dataset": 0.1}
    (run_dir / "candidate_dataset_report.json").write_text(
        json.dumps({"performance_evidence": evidence})
    )


def test_backtest_gate_passes_when_dataset_ready_and_performance_passed(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _run_with(gate_a_passed=True)
    _write_report(ctx, run.run_id, performance_passed=True)
    res = step_backtest_gate(run, ctx, Progress())
    assert res.passed is True
    assert res.gate_results["backtest_gate_passed"] is True
    assert res.error is None
    assert (tmp_path / run.run_id / "backtest_gate_report.json").is_file()


def test_backtest_gate_fails_when_performance_not_passed(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _run_with(gate_a_passed=True)
    _write_report(ctx, run.run_id, performance_passed=False)
    res = step_backtest_gate(run, ctx, Progress())
    assert res.passed is False
    assert res.summary["backtest_gate_blockers"] == ["performance_or_value_added_not_passed"]
    assert res.error == "backtest_gate_not_passed"


def test_backtest_gate_fails_when_dataset_not_ready(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _run_with(gate_a_passed=False)
    _write_report(ctx, run.run_id, performance_passed=True)
    res = step_backtest_gate(run, ctx, Progress())
    assert res.passed is False
    assert "dataset_readiness_gate_a_not_passed" in res.summary["backtest_gate_blockers"]


def test_backtest_gate_fails_when_evidence_block_absent(tmp_path: Path) -> None:
    ctx = StepContext(artifacts_dir=tmp_path)
    run = _run_with(gate_a_passed=True)
    _write_report(ctx, run.run_id, performance_passed=None)  # no performance_evidence content
    res = step_backtest_gate(run, ctx, Progress())
    assert res.passed is False
    assert res.summary["performance_passed"] is False


def test_backtest_gate_is_implemented_and_depends_on_ml_training() -> None:
    assert WorkflowStep.backtest_gate in wf.IMPLEMENTED_STEPS
    assert wf.DEPENDENCIES[WorkflowStep.backtest_gate] == WorkflowStep.ml_training
    # Locked until ML training passes (no orders, just the promotion verdict).
    run = wf.new_run("r1", datetime.now(UTC))
    assert run.steps[WorkflowStep.backtest_gate].status != StepStatus.passed
    assert run.steps[WorkflowStep.backtest_gate].blocked_reason == "requires_ML_TRAINING_passed"

