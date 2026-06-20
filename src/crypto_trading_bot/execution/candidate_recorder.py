"""Candidate-event sinks: persist every generated candidate, then label the executed ones.

The :class:`PortfolioPaperRunner` emits each candidate it generates to a :class:`CandidateSink` -
once at generation (selected, rejected, or skipped) and again, for the one candidate that was
actually executed, when its trade closes (outcome labels).
This is what makes the unbiased ``candidate_events`` dataset real instead of a schema-only promise.

Two sinks are provided:

* :class:`ListCandidateSink` - in-memory, for tests and dry runs (no DB);
* :class:`DbCandidateSink` - persists rows via :class:`CandidateEventRepository`, tagged with the
  run's ``bot_instance_id`` / ``session_id`` / ``trading_mode``.

The runner stays decoupled from persistence: with ``candidate_sink=None`` it behaves exactly as
before (pure backtest, no DB), so the existing experiment/OOS paths are unaffected.
"""

from __future__ import annotations

from typing import Protocol

from crypto_trading_bot.db.repositories import CandidateEventRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.ml.candidate_dataset import CandidateOutcome, candidate_to_event
from crypto_trading_bot.signals.candidates import CandidateSignal


class CandidateSink(Protocol):
    """Receives candidates at generation and outcome labels when an executed trade closes."""

    def record(self, candidate: CandidateSignal) -> None:
        """Persist a generated candidate (selected, rejected, or skipped) at decision time."""
        ...

    def update_outcome(self, candidate_id: str, outcome: CandidateOutcome) -> None:
        """Attach realised outcome labels to a previously-recorded (executed) candidate."""
        ...


class ListCandidateSink:
    """In-memory sink: keeps recorded candidates and applies outcomes onto the matching row."""

    def __init__(self) -> None:
        self.recorded: list[CandidateSignal] = []
        self.outcomes: dict[str, CandidateOutcome] = {}

    def record(self, candidate: CandidateSignal) -> None:
        self.recorded.append(candidate)

    def update_outcome(self, candidate_id: str, outcome: CandidateOutcome) -> None:
        self.outcomes[candidate_id] = outcome

    # convenience views for tests --------------------------------------------
    def by_status(self, status: str) -> list[CandidateSignal]:
        return [c for c in self.recorded if c.selection_status == status]

    def selected(self) -> list[CandidateSignal]:
        return self.by_status("selected")


class DbCandidateSink:
    """Persisting sink: writes candidate rows and labels executed ones via the repository."""

    def __init__(
        self,
        database: Database,
        *,
        bot_instance_id: str,
        session_id: str | None = None,
        trading_mode: str | None = None,
    ) -> None:
        self.database = database
        self.bot_instance_id = bot_instance_id
        self.session_id = session_id
        self.trading_mode = trading_mode

    def record(self, candidate: CandidateSignal) -> None:
        event = candidate_to_event(
            candidate,
            bot_instance_id=self.bot_instance_id,
            session_id=self.session_id,
            trading_mode=self.trading_mode,
        )
        with self.database.session() as session:
            CandidateEventRepository(session).add(event)

    def update_outcome(self, candidate_id: str, outcome: CandidateOutcome) -> None:
        with self.database.session() as session:
            CandidateEventRepository(session).set_outcome(
                candidate_id,
                bot_instance_id=self.bot_instance_id,
                outcome_r=outcome.realized_R,
                mfe_r=outcome.MFE_R,
                mae_r=outcome.MAE_R,
                hit_stop_first=outcome.hit_stop_first,
                positive_r=outcome.positive_R,
                time_to_exit=outcome.time_to_exit_bars,
            )
