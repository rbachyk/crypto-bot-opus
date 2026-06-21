"""Demo runner: strategy → risk → demo orders, with a fake demo client (no network)."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command

from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.enums import ExecState
from crypto_trading_bot.exchange.bybit.mapper import ExchangeOrder, ExchangePosition
from crypto_trading_bot.execution.demo_session import DemoTradingSession
from tests.conftest import alembic_config, make_settings
from tests.execution.helpers import OneShotStrategy, candle, long_signal

D = Decimal


def _history(n: int = 30) -> list:
    # Flat-ish candles around 100 so a long with stop 95 is a valid 5% stop.
    return [candle(i, "100", "100.4", "99.6", "100") for i in range(n)]


class _FakeDemoClient:
    """Records place_order calls; configurable open position + wallet equity."""

    def __init__(self, *, position: ExchangePosition | None = None, equity: str = "100") -> None:
        self._position = position
        self._equity = equity
        self.placed: list[dict] = []

    def get_wallet_balance(self, *, account_type: str = "UNIFIED") -> dict:
        return {"list": [{"totalEquity": self._equity}]}

    def get_positions(self, *, symbol: str | None = None) -> list[ExchangePosition]:
        return [self._position] if self._position is not None else []

    def place_order(self, **kw) -> ExchangeOrder:
        self.placed.append(kw)
        return ExchangeOrder(
            client_order_id=kw["client_order_id"], exchange_order_id="ex1", symbol=kw["symbol"],
            side=str(kw["side"]), order_type="Market", quantity=kw["qty"],
            filled_quantity=kw["qty"], avg_price=None, status=ExecState.filled,
        )

    def close(self) -> None: ...


@pytest.fixture()
def fresh_db(tmp_path: Path) -> Iterator[Database]:
    url = f"sqlite:///{tmp_path / 'demo.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    try:
        yield db
    finally:
        db.dispose()


def _session(
    fresh_db, client, *, place=True, strategy=None, enable_demo=True
) -> DemoTradingSession:
    # Demo placement requires the master switch ON (P2P); tests that verify real placement opt in.
    settings = make_settings(enable_demo_trading=enable_demo)
    return DemoTradingSession(
        fresh_db, settings, symbol="ETHUSDT",
        strategy=strategy or OneShotStrategy(30, long_signal()), client=client, place=place,
    )


def test_flat_plus_approved_signal_places_a_demo_order(fresh_db: Database) -> None:
    client = _FakeDemoClient()
    with _session(fresh_db, client) as run:
        result = run.step(_history(30))
    assert result.action == "enter" and result.client_order_id is not None
    assert len(client.placed) == 1
    placed = client.placed[0]
    assert placed["symbol"] == "ETHUSDT" and placed["client_order_id"].startswith("CBOT_OPUS-")
    assert placed["stop_loss"] == D("95")  # stop/target attached to the order


def test_dry_run_records_but_places_nothing(fresh_db: Database) -> None:
    client = _FakeDemoClient()
    with _session(fresh_db, client, place=False) as run:
        result = run.step(_history(30))
    assert result.action == "enter_dry" and client.placed == []


def test_place_requested_but_demo_disabled_downgrades_to_dry_run(fresh_db: Database) -> None:
    # Master switch (P2P): --place is honoured only when ENABLE_DEMO_TRADING is true.
    client = _FakeDemoClient()
    with _session(fresh_db, client, place=True, enable_demo=False) as run:
        assert run.place is False and run.place_requested is True
        result = run.step(_history(30))
    assert result.action == "enter_dry" and client.placed == []  # nothing sent to the exchange


def test_no_signal_is_no_trade(fresh_db: Database) -> None:
    client = _FakeDemoClient()
    # OneShotStrategy fires only at len==30; feed 25 → flat.
    with _session(fresh_db, client) as run:
        result = run.step(_history(25))
    assert result.action == "no_trade" and client.placed == []


def test_open_position_holds(fresh_db: Database) -> None:
    pos = ExchangePosition(
        symbol="ETHUSDT", side="Buy", size=D("0.1"), entry_price=D("100"), unrealized_pnl=D("0")
    )
    client = _FakeDemoClient(position=pos)
    with _session(fresh_db, client) as run:
        result = run.step(_history(30))
        rec = run.reconcile()
    assert result.action == "hold" and client.placed == []
    assert rec.exchange_open is True and rec.exchange_size == D("0.1")


def test_emergency_stop_blocks(fresh_db: Database) -> None:
    client = _FakeDemoClient()
    with _session(fresh_db, client) as run:
        result = run.step(_history(30), emergency_stop=True)
    assert result.action == "blocked" and client.placed == []


def test_account_stream_records_fills_deduped_and_positions(fresh_db: Database) -> None:
    import json

    from crypto_trading_bot.db.models import AccountSnapshot, Fill
    from crypto_trading_bot.db.session import Database as _Db  # noqa: F401
    from crypto_trading_bot.exchange.bybit.private_websocket import BybitPrivateWebSocket
    from crypto_trading_bot.execution.demo_account_stream import DemoAccountStream

    def exec_frame() -> str:
        return json.dumps({"topic": "execution", "data": [{
            "symbol": "ETHUSDT", "orderId": "o1", "orderLinkId": "CBOT_OPUS-1", "execId": "e1",
            "side": "Buy", "execPrice": "100", "execQty": "0.1", "execFee": "0.01"}]})

    def position_frame() -> str:
        return json.dumps({"topic": "position", "data": [{
            "symbol": "ETHUSDT", "side": "Buy", "size": "0.1", "avgPrice": "100",
            "unrealisedPnl": "0"}]})

    class _Fake:
        def __init__(self, msgs: list[str]) -> None:
            self.msgs = list(msgs)
        def send(self, m: str) -> None: ...
        def recv(self) -> str:
            return self.msgs.pop(0) if self.msgs else ""
        def close(self) -> None: ...

    frames = [json.dumps({"op": "auth", "success": True}), exec_frame(), exec_frame(),
              position_frame()]  # exec twice → must dedupe by execId
    ws = BybitPrivateWebSocket(
        "k", "s", transport_factory=lambda url: _Fake(frames), ping_interval=999
    )
    settings = make_settings()
    stream = DemoAccountStream(ws, database=fresh_db, settings=settings, session_id="sess1")
    stream.run(stop=lambda: stream.fills >= 1 and stream.position_updates >= 1)

    assert stream.fills == 1  # the duplicate exec was deduped
    with fresh_db.session() as session:
        from sqlalchemy import select

        fills = list(session.scalars(select(Fill)).all())
        snaps = list(session.scalars(select(AccountSnapshot)).all())
    assert len(fills) == 1 and fills[0].session_id == "sess1" and fills[0].price == D("100")
    assert len(snaps) >= 1 and snaps[0].session_id == "sess1"


def test_session_opens_and_closes_demo_trading_session(fresh_db: Database) -> None:
    from crypto_trading_bot.db.models import TradingSession

    client = _FakeDemoClient(equity="123")
    with _session(fresh_db, client) as run:
        run.step(_history(30))
        sid = run.session_id
    with fresh_db.session() as session:
        from sqlalchemy import select

        row = session.scalar(select(TradingSession).where(TradingSession.session_id == sid))
        assert row is not None
        assert row.trading_mode == "bybit_demo" and row.status == "closed"
        assert row.ending_equity == D("123")  # parsed from the wallet on close
