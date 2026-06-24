"""Operational guidance for real dashboard-controlled runs (P2F).

Two pure helpers the dashboard leans on so the operator is never guessing:

* :func:`recommended_next_action` - given a run's state, returns *exactly one* next thing to do
  (create a workflow, run a step, inspect a failed artifact, wait for a job, or - once all evidence
  is in - what the Gate A / ML-readiness verdict means). It never recommends training ML; at most it
  says ML *can be unlocked in the next phase*.

No I/O here; the service supplies state and persistence. ML/demo/mainnet stay locked.
"""

from __future__ import annotations

from crypto_trading_bot.research.workflow import (
    IMPLEMENTED_STEPS,
    ORDER,
    StepStatus,
    WorkflowRun,
    WorkflowStep,
)

# Which artifact to inspect when a given step fails.
_FAIL_ARTIFACT: dict[WorkflowStep, str] = {
    WorkflowStep.symbol_discovery: "symbol_discovery.json",
    WorkflowStep.symbol_selection: "selected_symbols_50.json",
    WorkflowStep.historical_download: "historical_download_report.json",
    WorkflowStep.download_validation: "download_validation_report.json",
    WorkflowStep.data_validation: "historical_quality_report.json",
    WorkflowStep.universe_selection: "universe_50.json",
    WorkflowStep.multi_timeframe_build: "timeframe_quality_report.json",
    WorkflowStep.candidate_generation: "candidate_dataset_report.json",
    WorkflowStep.dataset_evidence_gate: "candidate_dataset_report.json",
    WorkflowStep.threshold_diagnostics: "threshold_diagnostics.json",
    WorkflowStep.ml_readiness_gate: "ml_readiness_report.json",
    WorkflowStep.backtest_gate: "backtest_gate_report.json",
}
# The linear chain to ML readiness. ML_TRAINING and BACKTEST_GATE are implemented but gated (by
# ml_ready/gate_a and by ml_training respectively), so they are recommended in the verdict block
# below in their own order, never as the loop's "next unfinished step".
_DEFERRED = (WorkflowStep.ml_training, WorkflowStep.backtest_gate)
_IMPLEMENTED_ORDER = tuple(
    s for s in ORDER if s in IMPLEMENTED_STEPS and s not in _DEFERRED
)


def _action(action: str, detail: str, target: str | None = None) -> dict[str, str | None]:
    return {"action": action, "detail": detail, "target_step": target}


def recommended_next_action(
    run: WorkflowRun | None,
    *,
    gate_a_passed: bool,
    ml_ready: bool,
    active_job_step: str | None = None,
) -> dict[str, str | None]:
    """Return the single recommended next action for the current workflow state."""
    if run is None:
        return _action("create_workflow", "Create a research workflow.")
    if active_job_step is not None:
        return _action(
            "wait",
            f"Wait for {active_job_step} to finish, or cancel it if needed.",
            active_job_step,
        )
    for step in _IMPLEMENTED_ORDER:
        st = run.steps[step].status
        if st == StepStatus.passed:
            continue
        if st == StepStatus.failed:
            artifact = _FAIL_ARTIFACT[step]
            suffix = (
                " and fix the CSV files." if step == WorkflowStep.data_validation
                else " ML training remains locked." if step == WorkflowStep.ml_readiness_gate
                else "."
            )
            return _action(
                "inspect_artifact", f"{step.value} failed - inspect {artifact}{suffix}", step.value
            )
        if st == StepStatus.stale:
            return _action("rerun_step", f"Re-run {step.value} - its inputs changed.", step.value)
        # not_started / blocked: the first unfinished implemented step is the one to run next.
        return _action("run_step", f"Run {run.steps[step].action_label}.", step.value)

    # Every implemented step passed - report the evidence verdict (never recommend training).
    if not gate_a_passed:
        return _action(
            "collect_more_evidence",
            "Gate A not passed - collect more historical data or improve candidate coverage; "
            "do not train ML.",
        )
    if not ml_ready:
        return _action(
            "ml_locked",
            "Inspect ml_readiness_report.json - ML training remains locked until ml_ready is true.",
        )
    # Gate A passed AND the dataset is ready -> ML training (R6) can run.
    if run.steps[WorkflowStep.ml_training].status != StepStatus.passed:
        return _action(
            "run_step", "Run Train ML (offline signal-quality model).",
            WorkflowStep.ml_training.value,
        )
    # ML trained -> the backtest gate (Gate A backtest->paper verdict) is the next step.
    backtest = run.steps[WorkflowStep.backtest_gate].status
    if backtest == StepStatus.passed:
        return _action(
            "backtest_gate_passed",
            "Gate A passed - the strategy shows promotion edge. Promoting to a paper session is a "
            "human decision; the paper step stays locked.",
        )
    if backtest == StepStatus.failed:
        return _action(
            "inspect_artifact",
            "Backtest gate failed - inspect backtest_gate_report.json; the strategy has not shown "
            "edge after costs, or the ranked selector did not beat the baselines.",
            WorkflowStep.backtest_gate.value,
        )
    return _action(
        "run_step", "Run the backtest gate (Gate A backtest->paper verdict).",
        WorkflowStep.backtest_gate.value,
    )
