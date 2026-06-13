"""Repository CRUD, Decimal precision, instance scoping, audit, and secret hygiene."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from crypto_trading_bot.db.repositories import (
    AuditEventRepository,
    ClosedTradeRepository,
    ConfigSnapshotRepository,
    FillRepository,
    OrderRepository,
    PositionRepository,
    assert_no_secret_keys,
)
from tests.conftest import make_settings

INSTANCE = "opus"


def test_order_create_read_update(session: Session) -> None:
    repo = OrderRepository(session)
    order = repo.create(
        bot_instance_id=INSTANCE,
        client_order_id="CBOT_OPUS-abc",
        symbol="ETHUSDT",
        side="buy",
        order_type="limit",
        status="new",
        trading_mode="paper",
        quantity=Decimal("0.10"),
        price=Decimal("2500.50"),
    )
    assert order.id

    fetched = repo.get(order.id)
    assert fetched is not None
    assert fetched.client_order_id == "CBOT_OPUS-abc"

    repo.update(fetched, status="filled", filled_quantity=Decimal("0.10"))
    again = repo.get(order.id)
    assert again is not None
    assert again.status == "filled"
    assert again.filled_quantity == Decimal("0.10")

    by_coid = repo.get_by_client_order_id("CBOT_OPUS-abc")
    assert by_coid is not None and by_coid.id == order.id


def test_decimal_precision_is_preserved(session: Session) -> None:
    repo = OrderRepository(session)
    qty = Decimal("0.123456789012345678")  # 18 dp
    price = Decimal("1234.876500000000000001")
    order = repo.create(
        bot_instance_id=INSTANCE,
        client_order_id="CBOT_OPUS-prec",
        symbol="ETHUSDT",
        side="sell",
        order_type="limit",
        status="new",
        trading_mode="paper",
        quantity=qty,
        price=price,
    )
    session.expire(order)  # force a reload from the database
    reloaded = repo.get(order.id)
    assert reloaded is not None
    assert isinstance(reloaded.quantity, Decimal)
    assert reloaded.quantity == qty
    assert reloaded.price == price


def test_tiny_and_negative_decimals_round_trip(session: Session) -> None:
    trades = ClosedTradeRepository(session)
    tiny = Decimal("0.000000000000000001")  # 1e-18, smallest at scale 18
    trade = trades.create(
        bot_instance_id=INSTANCE,
        symbol="ETHUSDT",
        side="buy",
        trading_mode="paper",
        quantity=Decimal("1"),
        entry_price=Decimal("2000"),
        exit_price=Decimal("1999.5"),
        gross_pnl=Decimal("-0.5"),
        fees=tiny,
        funding=Decimal("0"),
        net_pnl=Decimal("-0.500000000000000001"),
        r_multiple=Decimal("-1.25"),
    )
    session.expire(trade)
    reloaded = trades.get(trade.id)
    assert reloaded is not None
    assert reloaded.fees == tiny
    assert reloaded.net_pnl == Decimal("-0.500000000000000001")
    assert reloaded.r_multiple == Decimal("-1.25")


def test_records_include_bot_instance_id(session: Session) -> None:
    order = OrderRepository(session).create(
        bot_instance_id=INSTANCE,
        client_order_id="CBOT_OPUS-x",
        symbol="ETHUSDT",
        side="buy",
        order_type="market",
        status="new",
        trading_mode="paper",
        quantity=Decimal("1"),
    )
    pos = PositionRepository(session).create(
        bot_instance_id=INSTANCE,
        symbol="ETHUSDT",
        side="buy",
        quantity=Decimal("1"),
        entry_price=Decimal("2000"),
        leverage=Decimal("2"),
        unrealized_pnl=Decimal("0"),
        realized_pnl=Decimal("0"),
        is_open=True,
        trading_mode="paper",
    )
    assert order.bot_instance_id == INSTANCE
    assert pos.bot_instance_id == INSTANCE


def test_bot_instance_id_is_required_by_schema(session: Session) -> None:
    # bot_instance_id is NOT NULL; flushing a row without it must fail.
    repo = OrderRepository(session)
    with pytest.raises(IntegrityError):
        repo.create(
            client_order_id="CBOT_OPUS-noinst",
            symbol="ETHUSDT",
            side="buy",
            order_type="market",
            status="new",
            trading_mode="paper",
            quantity=Decimal("1"),
        )


def test_instance_scoped_listing(session: Session) -> None:
    repo = OrderRepository(session)
    for inst in ("opus", "opus", "codex"):
        repo.create(
            bot_instance_id=inst,
            client_order_id=f"CID-{inst}-{repo.count()}",
            symbol="ETHUSDT",
            side="buy",
            order_type="market",
            status="new",
            trading_mode="paper",
            quantity=Decimal("1"),
        )
    assert repo.count(bot_instance_id="opus") == 2
    assert repo.count(bot_instance_id="codex") == 1
    opus_orders = repo.list(bot_instance_id="opus")
    assert {o.bot_instance_id for o in opus_orders} == {"opus"}


def test_fill_links_to_order(session: Session) -> None:
    order = OrderRepository(session).create(
        bot_instance_id=INSTANCE,
        client_order_id="CBOT_OPUS-f",
        symbol="ETHUSDT",
        side="buy",
        order_type="market",
        status="filled",
        trading_mode="paper",
        quantity=Decimal("1"),
    )
    fills = FillRepository(session)
    fills.create(
        bot_instance_id=INSTANCE,
        order_id=order.id,
        symbol="ETHUSDT",
        side="buy",
        price=Decimal("2000.25"),
        quantity=Decimal("1"),
        fee=Decimal("0.0012"),
        trading_mode="paper",
    )
    linked = fills.for_order(order.id)
    assert len(linked) == 1
    assert linked[0].fee == Decimal("0.0012")


def test_audit_events_store_and_query(session: Session) -> None:
    audit = AuditEventRepository(session)
    audit.record(
        bot_instance_id=INSTANCE,
        event_type="startup",
        message="bot started",
        severity="info",
        context={"mode": "paper"},
    )
    audit.record(
        bot_instance_id=INSTANCE,
        event_type="emergency_stop",
        message="manual stop",
        severity="critical",
    )
    audit.record(bot_instance_id="codex", event_type="startup", message="other bot")

    startups = audit.by_type("startup", bot_instance_id=INSTANCE)
    assert len(startups) == 1
    assert startups[0].context == {"mode": "paper"}
    assert audit.count(bot_instance_id=INSTANCE) == 2


def test_audit_event_rejects_secret_context(session: Session) -> None:
    audit = AuditEventRepository(session)
    with pytest.raises(ValueError, match="secret-like"):
        audit.record(
            bot_instance_id=INSTANCE,
            event_type="oops",
            message="leak",
            context={"api_key": "REAL-KEY-LEAK"},
        )


def test_config_snapshot_accepts_safe_config_and_rejects_secrets(session: Session) -> None:
    repo = ConfigSnapshotRepository(session)
    settings = make_settings()
    safe = settings.safe_public_config()

    # The safe public config must persist without tripping the secret guard,
    # including its boolean indicators (has_database_url, has_exchange_credentials).
    snap = repo.record_safe_config(
        bot_instance_id=INSTANCE,
        environment=settings.environment.value,
        trading_mode=settings.trading_mode.value,
        config=safe,
    )
    assert snap.config["bot_instance_id"] == "opus"

    # A raw secret value must be refused.
    with pytest.raises(ValueError, match="secret-like"):
        repo.record_safe_config(
            bot_instance_id=INSTANCE,
            environment="development",
            trading_mode="paper",
            config={"database_url": "postgresql://u:pw@h/db"},
        )


def test_secret_guard_rejects_secretstr_values() -> None:
    from pydantic import SecretStr

    with pytest.raises(ValueError, match="SecretStr"):
        assert_no_secret_keys({"anything": SecretStr("hidden")})
