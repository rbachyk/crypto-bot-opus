"""run_trading_session opens a TradingSession, tags its records, and closes it."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from sqlalchemy import select

from crypto_trading_bot.db.models import ClosedTrade, TradingSession
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.execution.models import RunMode
from crypto_trading_bot.execution.session import run_trading_session
from tests.conftest import alembic_config, make_settings
from tests.execution.helpers import OneShotStrategy, long_signal, winning_long_candles


def test_session_is_opened_tagged_and_closed(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'run.db'}"
    command.upgrade(alembic_config(url), "head")
    settings = make_settings(database_url=url, account_starting_capital_usd=100)

    result = run_trading_session(
        mode=RunMode.paper,
        candles=winning_long_candles(),
        settings=settings,
        strategy=OneShotStrategy(1, long_signal()),
    )
    assert result.trades_closed == 1

    db = Database(url)
    try:
        with db.session() as s:
            sessions = list(s.scalars(select(TradingSession)).all())
            trades = list(s.scalars(select(ClosedTrade)).all())
    finally:
        db.dispose()

    assert len(sessions) == 1
    run = sessions[0]
    assert run.trading_mode == "paper"
    assert run.status == "closed"  # closed at the end of the loop
    assert run.started_at is not None and run.ended_at is not None
    assert run.ending_equity is not None
    # The closed trade is tagged with this run — never floats free in the lake.
    assert len(trades) == 1
    assert trades[0].session_id == run.session_id
