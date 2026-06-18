"""Persist carry research (funding settlements + carry/basis reports) to the database.

Kept separate from the *pure* analyzers (`funding_carry.py`, `basis_carry.py`) because this
module does I/O: it opens a database session, upserts the public funding settlements that a
report was computed from, and stores one :class:`~crypto_trading_bot.db.models.CarryReport`
row. Like Gate A persistence, a stored row is **research evidence**, never an authorization
to trade — promotion to demo/live stays a gate-controlled change.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from crypto_trading_bot.analytics.basis_carry import BasisCarryReport
from crypto_trading_bot.analytics.funding_carry import FundingCarryReport
from crypto_trading_bot.config.settings import get_settings
from crypto_trading_bot.db.base import new_id
from crypto_trading_bot.db.repositories import CarryReportRepository, FundingRateRepository
from crypto_trading_bot.db.session import Database
from crypto_trading_bot.domain.market_data import FundingRate

if TYPE_CHECKING:
    from crypto_trading_bot.config.settings import Settings

CarryReportLike = FundingCarryReport | BasisCarryReport


def store_carry_report(
    rates: Sequence[FundingRate],
    report: CarryReportLike,
    *,
    report_type: str,
    extra: dict[str, object] | None = None,
    settings: Settings | None = None,
    database: Database | None = None,
) -> str:
    """Upsert ``rates`` and store one carry report; return the new ``run_id``.

    ``report_type`` is ``"funding"`` (perp-leg only) or ``"basis"`` (two-leg delta-neutral).
    ``extra`` is merged into the stored ``report`` JSON (e.g. the all-in financing block).
    ``settings``/``database`` default to the configured instance + URL; both are injectable
    so tests can target a throwaway database.
    """
    if report_type == "funding" and not isinstance(report, FundingCarryReport):
        raise TypeError("report_type 'funding' requires a FundingCarryReport")
    if report_type == "basis" and not isinstance(report, BasisCarryReport):
        raise TypeError("report_type 'basis' requires a BasisCarryReport")

    if isinstance(report, FundingCarryReport):
        net_annualized = report.static_net_annualized
        net_annualized_stress = None
        edge_positive = report.edge_positive
        edge_positive_stress = None
    else:
        net_annualized = report.total_net_annualized
        net_annualized_stress = report.total_net_annualized_stress
        edge_positive = report.edge_survives_basis
        edge_positive_stress = report.edge_survives_basis_stress

    report_json = report.to_dict()
    if extra:
        report_json = {**report_json, **extra}

    settings = settings or get_settings()
    owns_database = database is None
    database = database or Database.from_settings(settings)
    run_id = new_id()
    try:
        with database.session() as session:
            funding_repo = FundingRateRepository(session)
            for r in rates:
                funding_repo.upsert(
                    bot_instance_id=settings.bot_instance_id,
                    exchange=str(r.exchange),
                    symbol=r.symbol,
                    funding_time=r.funding_time,
                    rate=r.rate,
                    interval_hours=r.interval_hours,
                    source=r.source,
                )
            CarryReportRepository(session).create(
                bot_instance_id=settings.bot_instance_id,
                run_id=run_id,
                report_type=report_type,
                symbol=report.symbol,
                window_start=datetime.fromisoformat(report.start) if report.start else None,
                window_end=datetime.fromisoformat(report.end) if report.end else None,
                n_settlements=report.n_settlements,
                interval_hours=report.interval_hours,
                years=report.years,
                net_annualized=net_annualized,
                net_annualized_stress=net_annualized_stress,
                edge_positive=edge_positive,
                edge_positive_stress=edge_positive_stress,
                report=report_json,
            )
            session.commit()
    finally:
        if owns_database:
            database.dispose()
    return run_id
