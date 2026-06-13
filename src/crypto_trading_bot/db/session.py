"""Engine / session construction and a small ``Database`` convenience wrapper."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.db.base import Base


def build_engine(url: str, *, echo: bool = False) -> Engine:
    """Create a SQLAlchemy engine for ``url``.

    For SQLite (used in tests) a static pool keeps a single shared connection so
    an in-memory database survives across sessions within one engine.
    """
    if url.startswith("sqlite"):
        from sqlalchemy.pool import StaticPool

        connect_args = {"check_same_thread": False}
        if ":memory:" in url or url == "sqlite://":
            return create_engine(
                url,
                echo=echo,
                future=True,
                connect_args=connect_args,
                poolclass=StaticPool,
            )
        return create_engine(url, echo=echo, future=True, connect_args=connect_args)
    return create_engine(url, echo=echo, future=True, pool_pre_ping=True)


class Database:
    """Owns an engine + session factory and yields transactional sessions."""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        self.url = url
        self.engine: Engine = build_engine(url, echo=echo)
        self.session_factory: sessionmaker[Session] = sessionmaker(
            bind=self.engine, expire_on_commit=False, future=True
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Database:
        return cls(settings.database_dsn(), echo=settings.database_echo)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Provide a session that commits on success and rolls back on error."""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def create_all(self) -> None:
        """Create all tables directly (test/bootstrap convenience).

        Production schema management goes through Alembic migrations, not this.
        """
        Base.metadata.create_all(self.engine)

    def drop_all(self) -> None:
        Base.metadata.drop_all(self.engine)

    def dispose(self) -> None:
        self.engine.dispose()
