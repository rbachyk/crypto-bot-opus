"""Research workflow domain: ordered steps, dependency locking, and state (P2B).

The research pipeline (validate data -> select universe -> build timeframes -> generate candidates
-> evidence gate -> threshold diagnostics -> ML-readiness gate -> ... -> mainnet) is a **strictly
ordered, dependency-locked** sequence. A step is enabled only when its prerequisite has *passed*;
later trading/ML steps are visible but disabled until the evidence gates clear. Nothing here runs a
step or auto-promotes - this module is the pure state machine; :mod:`research.service` executes
steps and persists state.

Two extra locks beyond the linear chain (CLAUDE.md §2 safety):

* ``ML_TRAINING`` also requires the ML-readiness gate to actually report ``ml_ready == true`` - a
  passed gate step that found the dataset *not* ready still keeps training locked;
* ``MAINNET_GATE`` also requires explicit manual approval.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class WorkflowStep(StrEnum):
    """The ordered research/promotion steps (CLAUDE.md gates A-E mapped onto a workflow)."""

    symbol_discovery = "SYMBOL_DISCOVERY"
    symbol_selection = "SYMBOL_SELECTION"
    historical_download = "HISTORICAL_DOWNLOAD"
    download_validation = "DOWNLOAD_VALIDATION"
    data_validation = "DATA_VALIDATION"
    universe_selection = "UNIVERSE_SELECTION"
    multi_timeframe_build = "MULTI_TIMEFRAME_BUILD"
    candidate_generation = "CANDIDATE_GENERATION"
    dataset_evidence_gate = "DATASET_EVIDENCE_GATE"
    threshold_diagnostics = "THRESHOLD_DIAGNOSTICS"
    ml_readiness_gate = "ML_READINESS_GATE"
    ml_training = "ML_TRAINING"
    backtest_gate = "BACKTEST_GATE"
    paper_gate = "PAPER_GATE"
    demo_gate = "DEMO_GATE"
    mainnet_gate = "MAINNET_GATE"


class StepStatus(StrEnum):
    not_started = "NOT_STARTED"
    running = "RUNNING"
    passed = "PASSED"
    failed = "FAILED"
    blocked = "BLOCKED"
    stale = "STALE"
    cancelled = "CANCELLED"


# Exact dependency graph (each step -> its single required predecessor; SYMBOL_DISCOVERY has none).
DEPENDENCIES: dict[WorkflowStep, WorkflowStep | None] = {
    WorkflowStep.symbol_discovery: None,
    WorkflowStep.symbol_selection: WorkflowStep.symbol_discovery,
    WorkflowStep.historical_download: WorkflowStep.symbol_selection,
    WorkflowStep.download_validation: WorkflowStep.historical_download,
    WorkflowStep.data_validation: WorkflowStep.download_validation,
    WorkflowStep.universe_selection: WorkflowStep.data_validation,
    WorkflowStep.multi_timeframe_build: WorkflowStep.universe_selection,
    WorkflowStep.candidate_generation: WorkflowStep.multi_timeframe_build,
    WorkflowStep.dataset_evidence_gate: WorkflowStep.candidate_generation,
    WorkflowStep.threshold_diagnostics: WorkflowStep.dataset_evidence_gate,
    WorkflowStep.ml_readiness_gate: WorkflowStep.dataset_evidence_gate,
    WorkflowStep.ml_training: WorkflowStep.ml_readiness_gate,
    WorkflowStep.backtest_gate: WorkflowStep.ml_training,
    WorkflowStep.paper_gate: WorkflowStep.backtest_gate,
    WorkflowStep.demo_gate: WorkflowStep.paper_gate,
    WorkflowStep.mainnet_gate: WorkflowStep.demo_gate,
}

# The steps the workflow actually executes; the rest are visible-but-disabled (ML/trading - later).
IMPLEMENTED_STEPS: frozenset[WorkflowStep] = frozenset(
    {
        WorkflowStep.symbol_discovery,
        WorkflowStep.symbol_selection,
        WorkflowStep.historical_download,
        WorkflowStep.download_validation,
        WorkflowStep.data_validation,
        WorkflowStep.universe_selection,
        WorkflowStep.multi_timeframe_build,
        WorkflowStep.candidate_generation,
        WorkflowStep.dataset_evidence_gate,
        WorkflowStep.threshold_diagnostics,
        WorkflowStep.ml_readiness_gate,
        # R6 (P2Q): offline ML signal-quality training. Still gated behind ml_ready + gate_a_passed
        # (see blocked_reason); the model only ranks candidates, never trades.
        WorkflowStep.ml_training,
        # Gate A (§14) backtest->paper promotion verdict. Real pass/fail on the R9 promotion
        # evidence (edge after costs + ranked selector beats baselines); places no orders.
        WorkflowStep.backtest_gate,
    }
)

ORDER: tuple[WorkflowStep, ...] = tuple(WorkflowStep)

# Plain-language "what to do next" guidance shown per step in the dashboard (P2E).
STEP_GUIDANCE: dict[WorkflowStep, dict[str, str]] = {
    WorkflowStep.symbol_discovery: {
        "purpose": "List Bybit USDT linear perpetuals from public market metadata (no API key).",
        "next_if_passed": "Run Symbol Selection.",
        "blocked_if": "Always available first; uses a static fallback if the public API is down.",
    },
    WorkflowStep.symbol_selection: {
        "purpose": "Deterministically select exactly 50 eligible symbols (BTC/ETH included). With "
        "rotation enabled, the universe is frozen across runs and the bottom 5 rotate monthly.",
        "next_if_passed": "Run Historical Download.",
        "blocked_if": "Symbol discovery has not passed, or fewer than 50 eligible symbols.",
    },
    WorkflowStep.historical_download: {
        "purpose": "Download 1m public klines for the 50 symbols into data/historical/.",
        "next_if_passed": "Run Download Validation. This can take long; a worker must be active.",
        "blocked_if": "Symbol selection has not passed, or the date range is < 30 days.",
    },
    WorkflowStep.download_validation: {
        "purpose": "Verify all 50 files exist, cover the range, and pass integrity checks.",
        "next_if_passed": "Run Data Validation.",
        "blocked_if": "Historical download has not passed, or a symbol failed validation.",
    },
    WorkflowStep.data_validation: {
        "purpose": "Verify historical CSV files and date coverage.",
        "next_if_passed": "Run Universe Selection.",
        "blocked_if": "Download validation has not passed.",
    },
    WorkflowStep.universe_selection: {
        "purpose": "Select exactly 50 eligible symbols by liquidity and continuity.",
        "next_if_passed": "Build multi-timeframe data.",
        "blocked_if": "Data validation has not passed.",
    },
    WorkflowStep.multi_timeframe_build: {
        "purpose": "Resample 1m into 5m/15m/1h/4h and check warmup quality.",
        "next_if_passed": "Dry-run, then run Candidate Generation.",
        "blocked_if": "Universe selection has not passed.",
    },
    WorkflowStep.candidate_generation: {
        "purpose": "Generate candidate signals and labels from historical data.",
        "next_if_passed": "Run the Dataset Evidence Gate. This can take long; monitor progress.",
        "blocked_if": "Multi-timeframe build has not passed.",
    },
    WorkflowStep.dataset_evidence_gate: {
        "purpose": "Check candidate counts, labels and leakage form usable evidence.",
        "next_if_passed": "Run Threshold Diagnostics.",
        "blocked_if": "Candidate generation has not passed.",
    },
    WorkflowStep.threshold_diagnostics: {
        "purpose": "Report score-bucket distributions (diagnostic only; never tuned on).",
        "next_if_passed": "Run the ML Readiness Gate.",
        "blocked_if": "The dataset evidence gate has not passed.",
    },
    WorkflowStep.ml_readiness_gate: {
        "purpose": "Determine whether ML training may be unlocked.",
        "next_if_passed": "ML remains disabled until Gate A and readiness blockers clear.",
        "blocked_if": "The dataset evidence gate has not passed.",
    },
    WorkflowStep.ml_training: {
        "purpose": "Train the ML signal-quality model (later phase; locked).",
        "next_if_passed": "Backtest gate.",
        "blocked_if": "Gate A / ML readiness not passed (ml_ready must be true).",
    },
    WorkflowStep.backtest_gate: {
        "purpose": "Gate A (§14): backtest->paper promotion verdict on edge after costs + the "
        "ranked selector beating the first-valid/random-valid baselines. Places no orders.",
        "next_if_passed": "Paper gate (locked; promoting to a paper session is a human call).",
        "blocked_if": "ML training has not passed; fails until the strategy shows edge.",
    },
    WorkflowStep.paper_gate: {
        "purpose": "Paper-trading promotion gate (later phase; locked).",
        "next_if_passed": "Demo gate.",
        "blocked_if": "Backtest gate has not passed.",
    },
    WorkflowStep.demo_gate: {
        "purpose": "Bybit demo promotion gate (later phase; locked).",
        "next_if_passed": "Mainnet gate.",
        "blocked_if": "Paper gate has not passed.",
    },
    WorkflowStep.mainnet_gate: {
        "purpose": "Mainnet promotion gate (later phase; locked, manual approval).",
        "next_if_passed": "Carefully gated live trading (out of scope here).",
        "blocked_if": "Demo gate not passed or manual approval missing.",
    },
}
_ACTION_LABELS: dict[WorkflowStep, str] = {
    WorkflowStep.symbol_discovery: "Discover Bybit USDT perpetuals",
    WorkflowStep.symbol_selection: "Select 50 symbols",
    WorkflowStep.historical_download: "Download 1m history",
    WorkflowStep.download_validation: "Validate downloaded data",
    WorkflowStep.data_validation: "Validate historical data",
    WorkflowStep.universe_selection: "Select 50-symbol universe",
    WorkflowStep.multi_timeframe_build: "Build 5m/15m/1h/4h",
    WorkflowStep.candidate_generation: "Generate candidate dataset",
    WorkflowStep.dataset_evidence_gate: "Run evidence gate",
    WorkflowStep.threshold_diagnostics: "Run threshold diagnostics",
    WorkflowStep.ml_readiness_gate: "Check ML readiness",
    WorkflowStep.ml_training: "Train ML",
    WorkflowStep.backtest_gate: "Run backtest gate (Gate A)",
    WorkflowStep.paper_gate: "Paper gate (locked)",
    WorkflowStep.demo_gate: "Demo gate (locked)",
    WorkflowStep.mainnet_gate: "Mainnet gate (locked)",
}


@dataclass
class StepState:
    """The UI/API view of one step: status, lock state, last run, summary, and artifacts."""

    step: WorkflowStep
    status: StepStatus = StepStatus.not_started
    enabled: bool = False
    blocked_reason: str | None = None
    last_run_at: datetime | None = None
    summary: dict[str, object] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)
    params_hash: str | None = None  # the run params this step last executed under (for staleness)

    @property
    def implemented(self) -> bool:
        return self.step in IMPLEMENTED_STEPS

    @property
    def action_label(self) -> str:
        return _ACTION_LABELS[self.step]

    @property
    def guidance(self) -> dict[str, str]:
        return STEP_GUIDANCE[self.step]

    def to_dict(self) -> dict[str, object]:
        return {
            "step": self.step.value,
            "status": self.status.value,
            "enabled": self.enabled,
            "implemented": self.implemented,
            "blocked_reason": self.blocked_reason,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "summary": self.summary,
            "artifacts": self.artifacts,
            "action_label": self.action_label,
            "guidance": self.guidance,
        }


@dataclass
class ArtifactRecord:
    """One produced artifact, tracking which job created it and whether it is still current (P2D).

    A successful re-run of a step writes a fresh artifact; the previous record for the same
    (step, name) is marked ``superseded`` / ``current=False`` so the dashboard can show history
    without ever losing track of which file is the live one.
    """

    name: str
    relative_path: str
    step_id: str
    created_by_job_id: str | None = None
    created_at: str | None = None  # iso-8601
    current: bool = True
    superseded: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "relative_path": self.relative_path,
            "step_id": self.step_id,
            "created_by_job_id": self.created_by_job_id,
            "created_at": self.created_at,
            "current": self.current,
            "superseded": self.superseded,
        }


@dataclass
class WorkflowRun:
    """One research workflow run: its params, per-step state, artifacts, and gate results."""

    run_id: str
    created_at: datetime
    updated_at: datetime
    status: StepStatus = StepStatus.not_started
    current_step: str | None = None
    input_data_path: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    universe_size: int = 50
    selected_symbols: list[str] = field(default_factory=list)
    steps: dict[WorkflowStep, StepState] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)  # name -> relative path (current)
    artifact_records: list[ArtifactRecord] = field(default_factory=list)
    gate_results: dict[str, object] = field(default_factory=dict)
    error_message: str | None = None

    def params_hash(self) -> str:
        return f"{self.input_data_path}|{self.start_date}|{self.end_date}|{self.universe_size}"

    def step(self, step: WorkflowStep) -> StepState:
        return self.steps[step]

    @property
    def completed_steps(self) -> list[str]:
        return [s.value for s, st in self.steps.items() if st.status == StepStatus.passed]

    @property
    def blocked_steps(self) -> list[str]:
        return [s.value for s, st in self.steps.items() if st.status == StepStatus.blocked]

    @property
    def failed_steps(self) -> list[str]:
        return [s.value for s, st in self.steps.items() if st.status == StepStatus.failed]

    def to_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "status": self.status.value,
            "current_step": self.current_step,
            "input_data_path": self.input_data_path,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "universe_size": self.universe_size,
            "selected_symbols": self.selected_symbols,
            "completed_steps": self.completed_steps,
            "blocked_steps": self.blocked_steps,
            "failed_steps": self.failed_steps,
            "steps": [self.steps[s].to_dict() for s in ORDER],
            "artifacts": dict(self.artifacts),
            "artifact_records": [r.to_dict() for r in self.artifact_records],
            "gate_results": dict(self.gate_results),
            "error_message": self.error_message,
        }


def dump(run: WorkflowRun) -> dict[str, object]:
    """Full internal state for persistence (round-trips via :func:`load`)."""
    return {
        "run_id": run.run_id,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "status": run.status.value,
        "current_step": run.current_step,
        "input_data_path": run.input_data_path,
        "start_date": run.start_date,
        "end_date": run.end_date,
        "universe_size": run.universe_size,
        "selected_symbols": run.selected_symbols,
        "gate_results": run.gate_results,
        "artifacts": run.artifacts,
        "artifact_records": [r.to_dict() for r in run.artifact_records],
        "error_message": run.error_message,
        "steps": {
            s.value: {
                "status": st.status.value,
                "last_run_at": st.last_run_at.isoformat() if st.last_run_at else None,
                "summary": st.summary,
                "artifacts": st.artifacts,
                "params_hash": st.params_hash,
            }
            for s, st in run.steps.items()
        },
    }


def load(data: Mapping[str, Any]) -> WorkflowRun:
    """Reconstruct a :class:`WorkflowRun` from :func:`dump` output, then recompute lock state."""
    run = WorkflowRun(
        run_id=str(data["run_id"]),
        created_at=datetime.fromisoformat(str(data["created_at"])),
        updated_at=datetime.fromisoformat(str(data["updated_at"])),
        status=StepStatus(str(data["status"])),
        current_step=data.get("current_step"),
        input_data_path=data.get("input_data_path"),
        start_date=data.get("start_date"),
        end_date=data.get("end_date"),
        universe_size=int(data.get("universe_size", 50)),
        selected_symbols=list(data.get("selected_symbols", [])),
        gate_results=dict(data.get("gate_results", {})),
        artifacts=dict(data.get("artifacts", {})),
        artifact_records=[
            ArtifactRecord(
                name=str(r["name"]),
                relative_path=str(r["relative_path"]),
                step_id=str(r["step_id"]),
                created_by_job_id=r.get("created_by_job_id"),
                created_at=r.get("created_at"),
                current=bool(r.get("current", True)),
                superseded=bool(r.get("superseded", False)),
            )
            for r in data.get("artifact_records", [])
        ],
        error_message=data.get("error_message"),
    )
    raw_steps: dict = dict(data.get("steps", {}))
    for step in ORDER:
        s = raw_steps.get(step.value, {})
        last = s.get("last_run_at")
        run.steps[step] = StepState(
            step=step,
            status=StepStatus(s.get("status", StepStatus.not_started.value)),
            last_run_at=datetime.fromisoformat(last) if last else None,
            summary=dict(s.get("summary", {})),
            artifacts=list(s.get("artifacts", [])),
            params_hash=s.get("params_hash"),
        )
    recompute(run)
    return run


def new_run(
    run_id: str,
    now: datetime,
    *,
    input_data_path: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    universe_size: int = 50,
) -> WorkflowRun:
    """Create a fresh run with every step initialised and dependency-locked."""
    run = WorkflowRun(
        run_id=run_id, created_at=now, updated_at=now,
        input_data_path=input_data_path, start_date=start_date, end_date=end_date,
        universe_size=universe_size,
    )
    run.steps = {s: StepState(step=s) for s in ORDER}
    recompute(run)
    return run


def blocked_reason(
    step: WorkflowStep, run: WorkflowRun, *, manual_approval: bool = False
) -> str | None:
    """Why ``step`` is locked right now (``None`` if it is runnable)."""
    dep = DEPENDENCIES[step]
    if dep is not None and run.steps[dep].status != StepStatus.passed:
        return f"requires_{dep.value}_passed"
    if step == WorkflowStep.ml_training and not run.gate_results.get("gate_a_passed", False):
        return "requires_gate_a_passed"
    if step == WorkflowStep.ml_training and not run.gate_results.get("ml_ready", False):
        return "requires_ml_ready_true"
    if step == WorkflowStep.mainnet_gate and not manual_approval:
        return "requires_manual_approval"
    return None


def record_artifacts(
    run: WorkflowRun,
    step: WorkflowStep,
    artifacts: Mapping[str, str],
    *,
    job_id: str | None,
    created_at: str,
) -> None:
    """Append current artifact records for a successful step, superseding prior ones (P2D).

    ``artifacts`` maps logical name -> filename. Any existing *current* record for the same
    (step, filename) is flipped to ``superseded`` / ``current=False`` before the new record is
    appended, so the dashboard always sees exactly one current record per artifact.
    """
    for fname in artifacts.values():
        rel = f"{run.run_id}/{fname}"
        for existing in run.artifact_records:
            if existing.step_id == step.value and existing.name == fname and existing.current:
                existing.current = False
                existing.superseded = True
        run.artifact_records.append(
            ArtifactRecord(
                name=fname, relative_path=rel, step_id=step.value,
                created_by_job_id=job_id, created_at=created_at, current=True, superseded=False,
            )
        )


def mark_downstream_stale(run: WorkflowRun, step: WorkflowStep) -> None:
    """After a (re)run of ``step``, mark every later step that had *passed* as STALE.

    A re-run produces fresh artifacts, so any downstream evidence built on the previous run is out
    of date and must be re-run. Steps that never passed are untouched (still blocked/not-started).
    """
    idx = ORDER.index(step)
    for later in ORDER[idx + 1 :]:
        if run.steps[later].status == StepStatus.passed:
            run.steps[later].status = StepStatus.stale


def recompute(run: WorkflowRun, *, manual_approval: bool = False) -> None:
    """Recompute every step's enabled/blocked state from the dependency graph + gate results.

    A passed step whose recorded params no longer match the run's current params becomes STALE
    (its evidence is out of date and must be re-run). Never changes a step to PASSED/FAILED - only
    execution does that (in :mod:`research.service`).
    """
    current_hash = run.params_hash()
    for step in ORDER:
        state = run.steps[step]
        # Staleness: a previously-passed step run under different params is no longer valid.
        if state.status == StepStatus.passed and state.params_hash not in (None, current_hash):
            state.status = StepStatus.stale
        reason = blocked_reason(step, run, manual_approval=manual_approval)
        if reason is not None:
            state.enabled = False
            state.blocked_reason = reason
            if state.status in (StepStatus.not_started, StepStatus.blocked):
                state.status = StepStatus.blocked
        else:
            state.enabled = True
            state.blocked_reason = None
            if state.status == StepStatus.blocked:
                state.status = StepStatus.not_started
