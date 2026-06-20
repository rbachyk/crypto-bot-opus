"""Dashboard-controlled research workflow orchestrator (P2B).

The research/backtest/data/ML-preparation sequence is driven through a dependency-locked workflow
(see :mod:`research.workflow`) executed by :mod:`research.service`, not as ad-hoc offline scripts.
Offline CLIs remain as a manual fallback; the dashboard/API is the canonical control surface.
Research-only: nothing here places orders or starts demo/mainnet.
"""

from __future__ import annotations

from crypto_trading_bot.research.workflow import (
    DEPENDENCIES,
    IMPLEMENTED_STEPS,
    StepState,
    StepStatus,
    WorkflowRun,
    WorkflowStep,
    blocked_reason,
    new_run,
    recompute,
)

__all__ = [
    "DEPENDENCIES",
    "IMPLEMENTED_STEPS",
    "StepState",
    "StepStatus",
    "WorkflowRun",
    "WorkflowStep",
    "blocked_reason",
    "new_run",
    "recompute",
]
