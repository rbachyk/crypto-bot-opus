"""Declarative base, naming convention, and shared record scaffolding.

Every persisted operational record inherits :class:`RecordBase`, which guarantees
three columns are always present:

* ``id`` — opaque 32-char hex primary key (portable across backends);
* ``bot_instance_id`` — required, indexed; enforces A/B/C instance isolation so an
  Opus record can never be confused with a Codex/Claude record;
* ``created_at`` — timezone-aware creation timestamp.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Deterministic constraint/index names so Alembic autogenerate stays stable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def new_id() -> str:
    """Generate a new opaque primary-key value."""
    return uuid.uuid4().hex


def utcnow() -> datetime:
    """Timezone-aware 'now' (UTC). Used as a Python-side column default."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Project-wide declarative base."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class RecordBase(Base):
    """Abstract base for all operational records (instance-scoped, timestamped)."""

    __abstract__ = True

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    bot_instance_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
