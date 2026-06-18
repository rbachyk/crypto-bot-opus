"""Funding/basis carry persistence + read-only dashboard surface."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy.orm import Session

from crypto_trading_bot.analytics.basis_carry import BasisCarryPoint, analyze_basis_carry
from crypto_trading_bot.analytics.carry_persistence import store_carry_report
from crypto_trading_bot.analytics.funding_carry import analyze_funding_carry
from crypto_trading_bot.db.repositories import CarryReportRepository, FundingRateRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import Exchange, FundingRate, utc_from_millis
from tests.conftest import alembic_config, make_settings
from tests.dashboard.conftest import DashboardHarness

D = Decimal
_T0 = datetime(2024, 1, 1, tzinfo=UTC)


@pytest.fixture()
def fresh_database(tmp_path: Path) -> Iterator[Database]:
    """A throwaway migrated DB (committed writes won't leak into other tests)."""
    url = f"sqlite:///{tmp_path / 'carry.db'}"
    command.upgrade(alembic_config(url), "head")
    database = Database(url)
    try:
        yield database
    finally:
        database.dispose()


def _rates(n: int, rate: str = "0.0001") -> list[FundingRate]:
    return [
        FundingRate(
            exchange=Exchange.bybit,
            symbol="ETHUSDT",
            funding_time=_T0 + timedelta(hours=8 * i),
            rate=D(rate),
            interval_hours=8,
        )
        for i in range(n)
    ]


def _seed_carry(session: Session) -> None:
    repo = CarryReportRepository(session)
    repo.create(
        bot_instance_id="opus",
        run_id="fund1",
        report_type="funding",
        symbol="ETHUSDT",
        window_start=utc_from_millis(0),
        window_end=utc_from_millis(3_600_000),
        n_settlements=5984,
        interval_hours=8,
        years=D("5.46"),
        net_annualized=D("0.1303"),
        net_annualized_stress=None,
        edge_positive=True,
        edge_positive_stress=None,
        report={"static": {"net_annualized": "0.1303"}},
    )
    repo.create(
        bot_instance_id="opus",
        run_id="basis1",
        report_type="basis",
        symbol="ETHUSDT",
        window_start=utc_from_millis(0),
        window_end=utc_from_millis(3_600_000),
        n_settlements=5427,
        interval_hours=8,
        years=D("4.96"),
        net_annualized=D("0.0711"),
        net_annualized_stress=D("0.0700"),
        edge_positive=True,
        edge_positive_stress=True,
        report={
            "annualized": {"total_net": "0.0711"},
            "all_in": {
                "return_on_capital": "0.0474",
                "excess_over_risk_free": "0.0074",
                "edge_survives_financing": True,
            },
        },
    )


# --- funding-rate upsert ----------------------------------------------------


def test_funding_rate_upsert_is_idempotent(session: Session) -> None:
    repo = FundingRateRepository(session)
    common = {
        "bot_instance_id": "opus",
        "exchange": "bybit",
        "symbol": "ETHUSDT",
        "funding_time": utc_from_millis(0),
    }
    row, created = repo.upsert(**common, rate=D("0.0001"))
    assert created is True
    assert row.rate == D("0.0001")
    # Same natural key → update in place, not a new row.
    row2, created2 = repo.upsert(**common, rate=D("0.0002"))
    assert created2 is False
    assert row2.id == row.id
    assert row2.rate == D("0.0002")
    assert repo.count(bot_instance_id="opus") == 1


# --- carry report repository ------------------------------------------------


def test_carry_latest_by_type(session: Session) -> None:
    _seed_carry(session)
    repo = CarryReportRepository(session)
    assert repo.latest(bot_instance_id="opus", report_type="funding").run_id == "fund1"
    assert repo.latest(bot_instance_id="opus", report_type="basis").run_id == "basis1"
    # Most recent overall is the basis row (created last).
    assert repo.latest(bot_instance_id="opus").run_id == "basis1"
    assert repo.latest(bot_instance_id="other") is None


# --- store_carry_report end-to-end -----------------------------------------


def test_store_funding_report_persists_rates_and_report(
    fresh_database: Database,
) -> None:
    rates = _rates(1095)
    report = analyze_funding_carry(rates)
    settings = make_settings()
    run_id = store_carry_report(
        rates, report, report_type="funding", settings=settings, database=fresh_database
    )
    with fresh_database.session() as session:
        # All settlements upserted as reference data.
        assert (
            FundingRateRepository(session).count(bot_instance_id=settings.bot_instance_id) == 1095
        )
        stored = CarryReportRepository(session).latest(
            bot_instance_id=settings.bot_instance_id, report_type="funding"
        )
        assert stored is not None
        assert stored.run_id == run_id
        assert stored.edge_positive is report.edge_positive
        assert stored.net_annualized == report.static_net_annualized
        assert stored.net_annualized_stress is None


def test_store_basis_report_records_stress(fresh_database: Database) -> None:
    rates = _rates(3)
    points = [
        BasisCarryPoint(
            funding_time=r.funding_time,
            rate=r.rate,
            perp_price=D("101") if i == 0 else D("100"),
            spot_price=D("100"),
        )
        for i, r in enumerate(rates)
    ]
    report = analyze_basis_carry(points, symbol="ETHUSDT")
    settings = make_settings()
    store_carry_report(
        rates, report, report_type="basis", settings=settings, database=fresh_database
    )
    with fresh_database.session() as session:
        stored = CarryReportRepository(session).latest(
            bot_instance_id=settings.bot_instance_id, report_type="basis"
        )
        assert stored is not None
        assert stored.net_annualized_stress == report.total_net_annualized_stress
        assert stored.edge_positive_stress is report.edge_survives_basis_stress


def test_store_carry_report_merges_extra_into_report_json(fresh_database: Database) -> None:
    rates = _rates(3)
    report = analyze_funding_carry(rates)
    settings = make_settings()
    store_carry_report(
        rates,
        report,
        report_type="funding",
        extra={"all_in": {"excess_over_risk_free": "0.0074"}},
        settings=settings,
        database=fresh_database,
    )
    with fresh_database.session() as session:
        stored = CarryReportRepository(session).latest(
            bot_instance_id=settings.bot_instance_id, report_type="funding"
        )
        assert stored is not None
        assert stored.report["all_in"]["excess_over_risk_free"] == "0.0074"
        # Original analyzer fields are preserved alongside the merged extra.
        assert "static" in stored.report


def test_store_carry_report_rejects_type_mismatch(fresh_database: Database) -> None:
    rates = _rates(3)
    report = analyze_funding_carry(rates)
    with pytest.raises(TypeError, match="requires a BasisCarryReport"):
        store_carry_report(
            rates,
            report,  # type: ignore[arg-type]
            report_type="basis",
            settings=make_settings(),
            database=fresh_database,
        )


# --- dashboard read surface -------------------------------------------------


def test_carry_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/carry").status_code == 401


def test_carry_empty_when_no_runs(dash: DashboardHarness) -> None:
    body = dash.client.get("/carry", auth=dash.auth).json()
    assert body["funding"] is None
    assert body["basis"] is None


def test_carry_returns_latest_each_type(dash: DashboardHarness) -> None:
    dash.seed(_seed_carry)
    body = dash.client.get("/carry", auth=dash.auth).json()
    assert body["funding"]["report_type"] == "funding"
    assert body["funding"]["net_annualized"] == "0.1303"
    assert body["funding"]["edge_positive"] is True
    assert body["funding"]["net_annualized_stress"] is None
    assert body["basis"]["report_type"] == "basis"
    assert body["basis"]["net_annualized_stress"] == "0.0700"
    assert body["basis"]["edge_positive_stress"] is True
    # All-in financing block rides along in the stored report JSON.
    assert body["basis"]["report"]["all_in"]["excess_over_risk_free"] == "0.0074"
    assert "research evidence only" in body["note"]
