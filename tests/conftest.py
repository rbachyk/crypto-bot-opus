"""Shared test fixtures and factories.

The factories build :class:`Settings` in isolation from the developer's real
``.env`` / OS environment by passing ``_env_file=None`` and explicit keyword
arguments (init kwargs have the highest priority in pydantic-settings).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from crypto_trading_bot.config.settings import REQUIRED_MAINNET_ACKNOWLEDGEMENT, Settings
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import Environment, TradingMode
from crypto_trading_bot.domain.market_data import Exchange, Kline, Timeframe, utc_from_millis

# Project root (one level up from this tests/ directory).
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_settings(**overrides: Any) -> Settings:
    """Build a Settings instance with safe defaults, isolated from the env."""
    base: dict[str, Any] = {
        "environment": Environment.development,
        "trading_mode": TradingMode.paper,
        "bot_instance_id": "opus",
        "order_client_id_prefix": "CBOT_OPUS",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def make_valid_mainnet_settings(**overrides: Any) -> Settings:
    """Build a Settings instance that passes every mainnet hard gate."""
    base: dict[str, Any] = {
        "environment": Environment.mainnet,
        "trading_mode": TradingMode.live_mainnet,
        "enable_mainnet_trading": True,
        "mainnet_acknowledgement": REQUIRED_MAINNET_ACKNOWLEDGEMENT,
        "bybit_api_key": "key-not-a-real-secret",
        "bybit_api_secret": "secret-not-real",
        "dashboard_auth_enabled": True,
        "dashboard_auth_username": "admin",
        "dashboard_auth_password": "dashboard-secret",
    }
    base.update(overrides)
    return make_settings(**base)


@pytest.fixture()
def settings_factory() -> Callable[..., Settings]:
    return make_settings


# -------------------------------------------------------------------- market data
def make_kline(
    *,
    open_ms: int,
    timeframe: Timeframe = Timeframe.m1,
    symbol: str = "ETHUSDT",
    exchange: Exchange = Exchange.bybit,
    open: str = "2500.0",
    high: str = "2510.0",
    low: str = "2490.0",
    close: str = "2505.0",
    volume: str = "10.5",
    turnover: str | None = "26302.5",
) -> Kline:
    """Build a valid domain Kline anchored at ``open_ms`` (epoch milliseconds)."""
    return Kline(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        open_time=utc_from_millis(open_ms),
        close_time=utc_from_millis(open_ms + timeframe.milliseconds),
        open=Decimal(open),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
        turnover=Decimal(turnover) if turnover is not None else None,
        source={"provider": "test"},
    )


@pytest.fixture()
def kline_factory() -> Callable[..., Kline]:
    return make_kline


# --------------------------------------------------------------------------- db
def alembic_config(url: str) -> Config:
    """Build an Alembic config pointed at ``url`` (paths anchored to the repo)."""
    cfg = Config(os.path.join(_PROJECT_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(_PROJECT_ROOT, "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Resolve the test database URL.

    Uses ``TEST_DATABASE_URL`` when set (e.g. a Postgres DSN in CI), otherwise a
    throwaway on-disk SQLite database. ``DecimalType`` preserves Decimal exactly
    on both backends, so SQLite is sufficient to prove precision.
    """
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    db_file = tmp_path_factory.mktemp("db") / "test.db"
    return f"sqlite:///{db_file}"


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> Iterator[Database]:
    """A Database whose schema is built by running Alembic migrations to head."""
    command.upgrade(alembic_config(database_url), "head")
    db = Database(database_url)
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture()
def session(migrated_database: Database) -> Iterator[Session]:
    """A transactional session rolled back after each test for isolation."""
    connection = migrated_database.engine.connect()
    transaction = connection.begin()
    db_session = Session(bind=connection, expire_on_commit=False)
    try:
        yield db_session
    finally:
        db_session.close()
        # A failed flush (e.g. an expected IntegrityError) may already have rolled
        # the transaction back and deassociated it from the connection.
        if transaction.is_active:
            transaction.rollback()
        connection.close()


# --- P2H: research acquisition prerequisites (offline) -----------------------

#: The four acquisition steps that now precede DATA_VALIDATION (P2H).
ACQUISITION_PREREQS = (
    "SYMBOL_DISCOVERY", "SYMBOL_SELECTION", "HISTORICAL_DOWNLOAD", "DOWNLOAD_VALIDATION",
)


def run_acquisition_prereqs(
    service: object, run_id: str, *, start: str = "2024-01-01", end: str = "2024-02-20"
) -> None:
    """Enqueue+drain the four offline acquisition steps so DATA_VALIDATION becomes enabled.

    Synthetic (no input_data_path) runs use the offline download path - no network, no client.
    HISTORICAL_DOWNLOAD now requires a >= 30-day range (P2J-fix), so the run is given one here.
    """
    from crypto_trading_bot.research.workflow import WorkflowStep

    service.set_params(run_id, start_date=start, end_date=end)  # type: ignore[attr-defined]
    for step in ACQUISITION_PREREQS:
        service.enqueue_step(run_id, WorkflowStep(step))  # type: ignore[attr-defined]
        service.executor.drain()  # type: ignore[attr-defined]
