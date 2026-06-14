"""Fixtures for dashboard tests: a fresh migrated DB + authenticated TestClient."""

from __future__ import annotations

import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy.orm import Session

from crypto_trading_bot.dashboard.app import create_app
from crypto_trading_bot.db.repositories import ClosedTradeRepository, PositionRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import utc_from_millis
from tests.conftest import alembic_config, make_settings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

MIN = 60_000
D = Decimal
AUTH = ("admin", "secret")


@dataclass
class DashboardHarness:
    client: TestClient
    database: Database
    auth: tuple[str, str]

    def seed(self, fn: Callable[[Session], None]) -> None:
        with self.database.session() as session:
            fn(session)


@pytest.fixture()
def dash(tmp_path: Path) -> Iterator[DashboardHarness]:
    url = f"sqlite:///{tmp_path / 'dash.db'}"
    command.upgrade(alembic_config(url), "head")
    database = Database(url)
    settings = make_settings(dashboard_auth_password="secret")
    app = create_app(settings, database=database)
    try:
        yield DashboardHarness(client=TestClient(app), database=database, auth=AUTH)
    finally:
        database.dispose()


def make_closed_trade(session: Session, **over: Any) -> None:
    defaults: dict[str, Any] = {
        "bot_instance_id": "opus",
        "trading_mode": "paper",
        "symbol": "ETHUSDT",
        "side": "long",
        "quantity": D("0.1"),
        "entry_price": D("2000"),
        "exit_price": D("2010"),
        "gross_pnl": D("1"),
        "net_pnl": D("1"),
        "r_multiple": D("1"),
        "planned_rr": D("2"),
        "realized_rr": D("1"),
        "opened_at": utc_from_millis(0),
        "closed_at": utc_from_millis(MIN),
    }
    defaults.update(over)
    ClosedTradeRepository(session).create(**defaults)


def make_open_position(session: Session, **over: Any) -> None:
    defaults: dict[str, Any] = {
        "bot_instance_id": "opus",
        "trading_mode": "paper",
        "symbol": "ETHUSDT",
        "side": "long",
        "quantity": D("0.1"),
        "entry_price": D("2000"),
        "is_open": True,
    }
    defaults.update(over)
    PositionRepository(session).create(**defaults)
