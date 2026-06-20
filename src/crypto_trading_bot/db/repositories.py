"""Repositories: thin, typed data-access objects over a SQLAlchemy session.

Repositories never read or write secrets. ``ConfigSnapshotRepository`` actively
rejects any secret-like key, so a caller cannot accidentally persist an API key,
password, or the mainnet acknowledgement phrase.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Generic, TypeVar

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crypto_trading_bot.db.base import RecordBase
from crypto_trading_bot.db.base import utcnow as _utcnow
from crypto_trading_bot.db.models import (
    AccountSnapshot,
    AuditEvent,
    BotControlState,
    CandidateEvent,
    CarryReport,
    CarryRun,
    ClosedTrade,
    ConfigSnapshot,
    Fill,
    FundingRateRecord,
    GateAReport,
    Order,
    PerformanceSnapshot,
    Position,
    ResearchWorkflowJob,
    ResearchWorkflowRun,
    RiskDecision,
    StrategyDecision,
    StrategyExperiment,
    StrategySignal,
    TradingSession,
)

ModelT = TypeVar("ModelT", bound=RecordBase)

# Substrings that must never appear as keys in persisted config/status payloads.
_SECRET_KEY_PATTERNS = (
    "password",
    "secret",
    "api_key",
    "apikey",
    "token",
    "acknowledg",
    "private",
    "credential",
    "passwd",
    "database_url",
    "dsn",
)


def assert_no_secret_keys(payload: dict[str, Any]) -> None:
    """Reject persisting apparent secret *values* (recursively).

    The guard is a backstop against accidentally handing a raw settings dump to a
    repository. It rejects:

    * any ``SecretStr`` value, regardless of key; and
    * a non-empty *string* value under a secret-like key (e.g. ``api_key``,
      ``password``, ``database_url``).

    Boolean indicators such as ``has_database_url`` or ``has_exchange_credentials``
    are explicitly allowed — they reveal nothing sensitive. Safe public config
    (``Settings.safe_public_config()``) therefore passes unchanged.
    """
    for key, value in payload.items():
        lowered = str(key).lower()
        key_is_secretish = any(pattern in lowered for pattern in _SECRET_KEY_PATTERNS)
        if value.__class__.__name__ == "SecretStr":
            raise ValueError(f"Refusing to persist SecretStr value for key: {key!r}")
        if key_is_secretish and isinstance(value, str) and value.strip():
            raise ValueError(f"Refusing to persist secret-like value for key: {key!r}")
        if isinstance(value, dict):
            assert_no_secret_keys(value)


class BaseRepository(Generic[ModelT]):
    """Generic create/read/update access scoped by ``bot_instance_id``."""

    model: type[ModelT]

    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, **kwargs: Any) -> ModelT:
        obj = self.model(**kwargs)
        self.session.add(obj)
        self.session.flush()
        return obj

    def add(self, obj: ModelT) -> ModelT:
        self.session.add(obj)
        self.session.flush()
        return obj

    def get(self, record_id: str) -> ModelT | None:
        return self.session.get(self.model, record_id)

    def update(self, obj: ModelT, **changes: Any) -> ModelT:
        for field, value in changes.items():
            setattr(obj, field, value)
        self.session.flush()
        return obj

    def list(
        self,
        *,
        bot_instance_id: str | None = None,
        limit: int = 100,
        newest_first: bool = True,
        **filters: Any,
    ) -> list[ModelT]:
        stmt = select(self.model)
        if bot_instance_id is not None:
            stmt = stmt.where(self.model.bot_instance_id == bot_instance_id)
        for field, value in filters.items():
            stmt = stmt.where(getattr(self.model, field) == value)
        order_col = self.model.created_at
        stmt = stmt.order_by(order_col.desc() if newest_first else order_col.asc())
        stmt = stmt.limit(limit)
        return list(self.session.scalars(stmt).all())

    def count(self, *, bot_instance_id: str | None = None, **filters: Any) -> int:
        stmt = select(func.count()).select_from(self.model)
        if bot_instance_id is not None:
            stmt = stmt.where(self.model.bot_instance_id == bot_instance_id)
        for field, value in filters.items():
            stmt = stmt.where(getattr(self.model, field) == value)
        return int(self.session.scalar(stmt) or 0)


class OrderRepository(BaseRepository[Order]):
    model = Order

    def get_by_client_order_id(self, client_order_id: str) -> Order | None:
        stmt = select(Order).where(Order.client_order_id == client_order_id)
        return self.session.scalars(stmt).first()


class FillRepository(BaseRepository[Fill]):
    model = Fill

    def for_order(self, order_id: str) -> Sequence[Fill]:
        stmt = select(Fill).where(Fill.order_id == order_id).order_by(Fill.created_at.asc())
        return list(self.session.scalars(stmt).all())


class PositionRepository(BaseRepository[Position]):
    model = Position

    def open_positions(self, *, bot_instance_id: str) -> list[Position]:
        return self.list(bot_instance_id=bot_instance_id, is_open=True)


class ClosedTradeRepository(BaseRepository[ClosedTrade]):
    model = ClosedTrade


class StrategySignalRepository(BaseRepository[StrategySignal]):
    model = StrategySignal


class StrategyDecisionRepository(BaseRepository[StrategyDecision]):
    model = StrategyDecision


class RiskDecisionRepository(BaseRepository[RiskDecision]):
    model = RiskDecision


class AccountSnapshotRepository(BaseRepository[AccountSnapshot]):
    model = AccountSnapshot


class PerformanceSnapshotRepository(BaseRepository[PerformanceSnapshot]):
    model = PerformanceSnapshot


class AuditEventRepository(BaseRepository[AuditEvent]):
    model = AuditEvent

    def record(
        self,
        *,
        bot_instance_id: str,
        event_type: str,
        message: str,
        severity: str = "info",
        trading_mode: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> AuditEvent:
        if context is not None:
            assert_no_secret_keys(context)
        return self.create(
            bot_instance_id=bot_instance_id,
            event_type=event_type,
            message=message,
            severity=severity,
            trading_mode=trading_mode,
            context=context,
        )

    def by_type(self, event_type: str, *, bot_instance_id: str | None = None) -> list[AuditEvent]:
        return self.list(bot_instance_id=bot_instance_id, event_type=event_type)


class GateAReportRepository(BaseRepository[GateAReport]):
    model = GateAReport

    def latest_run_id(self, *, bot_instance_id: str) -> str | None:
        """The ``run_id`` of the most recently created Gate A run for this instance."""
        stmt = (
            select(GateAReport.run_id)
            .where(GateAReport.bot_instance_id == bot_instance_id)
            .order_by(GateAReport.created_at.desc())
            .limit(1)
        )
        return self.session.scalar(stmt)

    def for_run(self, run_id: str, *, bot_instance_id: str) -> list[GateAReport]:
        stmt = (
            select(GateAReport)
            .where(
                GateAReport.bot_instance_id == bot_instance_id,
                GateAReport.run_id == run_id,
            )
            .order_by(GateAReport.strategy_name.asc())
        )
        return list(self.session.scalars(stmt).all())


class FundingRateRepository(BaseRepository[FundingRateRecord]):
    """Upsert/read public funding settlements by natural key (exchange, symbol, time)."""

    model = FundingRateRecord

    def upsert(
        self,
        *,
        bot_instance_id: str,
        exchange: str,
        symbol: str,
        funding_time: Any,
        rate: Any,
        interval_hours: int = 8,
        source: dict[str, Any] | None = None,
    ) -> tuple[FundingRateRecord, bool]:
        """Insert the settlement or update the row with the same natural key.

        Returns ``(row, created)`` where ``created`` is True on insert.
        """
        existing = self.session.scalar(
            select(FundingRateRecord).where(
                FundingRateRecord.exchange == exchange,
                FundingRateRecord.symbol == symbol,
                FundingRateRecord.funding_time == funding_time,
            )
        )
        if existing is None:
            row = FundingRateRecord(
                bot_instance_id=bot_instance_id,
                exchange=exchange,
                symbol=symbol,
                funding_time=funding_time,
                rate=rate,
                interval_hours=interval_hours,
                source=source,
            )
            self.session.add(row)
            self.session.flush()
            return row, True
        existing.rate = rate
        existing.interval_hours = interval_hours
        existing.source = source
        self.session.flush()
        return existing, False


class CarryRunRepository(BaseRepository[CarryRun]):
    model = CarryRun

    def recent(self, *, bot_instance_id: str, limit: int = 25) -> list[CarryRun]:
        return self.list(bot_instance_id=bot_instance_id, limit=limit, newest_first=True)

    def by_run_id(self, run_id: str, *, bot_instance_id: str) -> CarryRun | None:
        stmt = select(CarryRun).where(
            CarryRun.bot_instance_id == bot_instance_id, CarryRun.run_id == run_id
        )
        return self.session.scalar(stmt)


class StrategyExperimentRepository(BaseRepository[StrategyExperiment]):
    model = StrategyExperiment

    def recent(self, *, bot_instance_id: str, limit: int = 100) -> list[StrategyExperiment]:
        return self.list(bot_instance_id=bot_instance_id, limit=limit, newest_first=True)

    def by_run_id(self, run_id: str, *, bot_instance_id: str) -> StrategyExperiment | None:
        stmt = select(StrategyExperiment).where(
            StrategyExperiment.bot_instance_id == bot_instance_id,
            StrategyExperiment.run_id == run_id,
        )
        return self.session.scalar(stmt)

    def cancel_active(self, *, bot_instance_id: str) -> int:
        """Mark every ``queued`` **and** ``running`` experiment ``cancelled``; returns the count.

        A queued job is skipped when the worker reaches it; a running job aborts cooperatively at
        its next progress checkpoint (within ~a second). Finished jobs are untouched.
        """
        active = self.session.scalars(
            select(StrategyExperiment).where(
                StrategyExperiment.bot_instance_id == bot_instance_id,
                StrategyExperiment.status.in_(("queued", "running")),
            )
        ).all()
        for exp in active:
            exp.status = "cancelled"
            exp.finished_at = _utcnow()
        return len(active)

    def delete_all(self, *, bot_instance_id: str) -> int:
        """Delete every experiment row for the instance (empties the queue); returns the count.

        A row deleted mid-run makes the in-flight backtest abort at its next checkpoint and any
        queued in-memory jobs no-op when the worker reaches them.
        """
        rows = self.session.scalars(
            select(StrategyExperiment).where(
                StrategyExperiment.bot_instance_id == bot_instance_id
            )
        ).all()
        for row in rows:
            self.session.delete(row)
        return len(rows)


class ResearchWorkflowRunRepository(BaseRepository[ResearchWorkflowRun]):
    """Persisted dashboard-controlled research workflow runs (P2B)."""

    model = ResearchWorkflowRun

    def recent(self, *, bot_instance_id: str, limit: int = 100) -> list[ResearchWorkflowRun]:
        return self.list(bot_instance_id=bot_instance_id, limit=limit, newest_first=True)

    def by_run_id(self, run_id: str, *, bot_instance_id: str) -> ResearchWorkflowRun | None:
        return self.session.scalar(
            select(ResearchWorkflowRun).where(
                ResearchWorkflowRun.bot_instance_id == bot_instance_id,
                ResearchWorkflowRun.run_id == run_id,
            )
        )


class ResearchWorkflowJobRepository(BaseRepository[ResearchWorkflowJob]):
    """Durable background jobs for research workflow steps (P2C)."""

    model = ResearchWorkflowJob

    _ACTIVE = ("QUEUED", "RUNNING", "CANCEL_REQUESTED")

    def by_job_id(self, job_id: str, *, bot_instance_id: str) -> ResearchWorkflowJob | None:
        return self.session.scalar(
            select(ResearchWorkflowJob).where(
                ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                ResearchWorkflowJob.job_id == job_id,
            )
        )

    def for_run(self, *, bot_instance_id: str, run_id: str) -> list[ResearchWorkflowJob]:
        return list(
            self.session.scalars(
                select(ResearchWorkflowJob)
                .where(
                    ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                    ResearchWorkflowJob.run_id == run_id,
                )
                .order_by(ResearchWorkflowJob.created_at.desc())
            ).all()
        )

    def active_for_run(
        self, *, bot_instance_id: str, run_id: str
    ) -> ResearchWorkflowJob | None:
        return self.session.scalar(
            select(ResearchWorkflowJob).where(
                ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                ResearchWorkflowJob.run_id == run_id,
                ResearchWorkflowJob.status.in_(self._ACTIVE),
            )
        )

    def queued(self, *, bot_instance_id: str) -> list[ResearchWorkflowJob]:
        """Queued jobs oldest-first (for a standalone worker that polls the DB)."""
        return list(
            self.session.scalars(
                select(ResearchWorkflowJob)
                .where(
                    ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                    ResearchWorkflowJob.status == "QUEUED",
                )
                .order_by(ResearchWorkflowJob.created_at.asc())
            ).all()
        )

    def running_or_cancel_requested(
        self, *, bot_instance_id: str
    ) -> list[ResearchWorkflowJob]:
        """Jobs a reaper must inspect: started but not finished (heartbeat may have expired)."""
        return list(
            self.session.scalars(
                select(ResearchWorkflowJob).where(
                    ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                    ResearchWorkflowJob.status.in_(("RUNNING", "CANCEL_REQUESTED")),
                )
            ).all()
        )

    def count_by_status(self, status: str, *, bot_instance_id: str) -> int:
        return len(
            list(
                self.session.scalars(
                    select(ResearchWorkflowJob).where(
                        ResearchWorkflowJob.bot_instance_id == bot_instance_id,
                        ResearchWorkflowJob.status == status,
                    )
                ).all()
            )
        )


class CandidateEventRepository(BaseRepository[CandidateEvent]):
    """One row per generated candidate signal (executed, rejected, or skipped)."""

    model = CandidateEvent

    def by_candidate_id(
        self, candidate_id: str, *, bot_instance_id: str
    ) -> CandidateEvent | None:
        return self.session.scalar(
            select(CandidateEvent).where(
                CandidateEvent.bot_instance_id == bot_instance_id,
                CandidateEvent.candidate_id == candidate_id,
            )
        )

    def for_session(self, *, bot_instance_id: str, session_id: str) -> list[CandidateEvent]:
        return list(
            self.session.scalars(
                select(CandidateEvent).where(
                    CandidateEvent.bot_instance_id == bot_instance_id,
                    CandidateEvent.session_id == session_id,
                )
            ).all()
        )

    def set_outcome(
        self,
        candidate_id: str,
        *,
        bot_instance_id: str,
        outcome_r: Decimal,
        mfe_r: Decimal,
        mae_r: Decimal,
        hit_stop_first: bool,
        positive_r: bool,
        time_to_exit: int,
    ) -> CandidateEvent | None:
        """Attach independently-realised outcome labels to a previously-recorded candidate row."""
        row = self.by_candidate_id(candidate_id, bot_instance_id=bot_instance_id)
        if row is None:
            return None
        return self.update(
            row,
            outcome_R=outcome_r,
            MFE_R=mfe_r,
            MAE_R=mae_r,
            hit_stop_first=hit_stop_first,
            positive_R=positive_r,
            time_to_exit=time_to_exit,
        )


class TradingSessionRepository(BaseRepository[TradingSession]):
    model = TradingSession

    def recent(self, *, bot_instance_id: str, limit: int = 200) -> list[TradingSession]:
        return self.list(bot_instance_id=bot_instance_id, limit=limit, newest_first=True)

    def by_session_id(self, session_id: str, *, bot_instance_id: str) -> TradingSession | None:
        stmt = select(TradingSession).where(
            TradingSession.bot_instance_id == bot_instance_id,
            TradingSession.session_id == session_id,
        )
        return self.session.scalar(stmt)

    def close(
        self, session_id: str, *, bot_instance_id: str, ending_equity: Any | None = None
    ) -> TradingSession | None:
        row = self.by_session_id(session_id, bot_instance_id=bot_instance_id)
        if row is not None:
            row.status = "closed"
            row.ended_at = _utcnow()
            if ending_equity is not None:
                row.ending_equity = ending_equity
        return row


class CarryReportRepository(BaseRepository[CarryReport]):
    model = CarryReport

    def latest(self, *, bot_instance_id: str, report_type: str | None = None) -> CarryReport | None:
        """The most recently created carry report for this instance (optionally typed)."""
        stmt = select(CarryReport).where(CarryReport.bot_instance_id == bot_instance_id)
        if report_type is not None:
            stmt = stmt.where(CarryReport.report_type == report_type)
        stmt = stmt.order_by(CarryReport.created_at.desc()).limit(1)
        return self.session.scalar(stmt)


class ConfigSnapshotRepository(BaseRepository[ConfigSnapshot]):
    model = ConfigSnapshot

    def record_safe_config(
        self,
        *,
        bot_instance_id: str,
        environment: str,
        trading_mode: str,
        config: dict[str, Any],
    ) -> ConfigSnapshot:
        """Persist a *safe* config snapshot, rejecting secret-like keys."""
        assert_no_secret_keys(config)
        return self.create(
            bot_instance_id=bot_instance_id,
            environment=environment,
            trading_mode=trading_mode,
            config=config,
        )


class BotControlStateRepository(BaseRepository[BotControlState]):
    model = BotControlState

    def get_or_create(self, *, bot_instance_id: str) -> BotControlState:
        stmt = select(BotControlState).where(BotControlState.bot_instance_id == bot_instance_id)
        existing = self.session.scalars(stmt).first()
        if existing is not None:
            return existing
        return self.create(
            bot_instance_id=bot_instance_id,
            new_entries_paused=False,
            emergency_stop_active=False,
        )

    def set_flags(
        self,
        *,
        bot_instance_id: str,
        new_entries_paused: bool | None = None,
        emergency_stop_active: bool | None = None,
        experiments_paused: bool | None = None,
        flatten_requested: bool = False,
    ) -> BotControlState:
        state = self.get_or_create(bot_instance_id=bot_instance_id)
        changes: dict[str, Any] = {"updated_at": _utcnow()}
        if new_entries_paused is not None:
            changes["new_entries_paused"] = new_entries_paused
        if emergency_stop_active is not None:
            changes["emergency_stop_active"] = emergency_stop_active
        if experiments_paused is not None:
            changes["experiments_paused"] = experiments_paused
        if flatten_requested:
            changes["flatten_requested_at"] = _utcnow()
        return self.update(state, **changes)

    def experiments_paused(self, *, bot_instance_id: str) -> bool:
        return bool(self.get_or_create(bot_instance_id=bot_instance_id).experiments_paused)
