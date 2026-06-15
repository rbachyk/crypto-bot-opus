"""Gate A persistence + read-only dashboard surface."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.db.repositories import GateAReportRepository
from crypto_trading_bot.domain.market_data import utc_from_millis
from tests.dashboard.conftest import DashboardHarness

D = Decimal


def _seed_run(session: Session, run_id: str = "run1") -> None:
    repo = GateAReportRepository(session)
    common = {
        "bot_instance_id": "opus",
        "run_id": run_id,
        "symbol": "ETHUSDT",
        "timeframe": "1h",
        "window_start": utc_from_millis(0),
        "window_end": utc_from_millis(3_600_000),
    }
    repo.create(
        **common,
        strategy_name="trend_continuation",
        strategy_version="0.1.0",
        config_version="abc",
        trade_count=120,
        net_profit=D("5"),
        expectancy_r=D("0.2"),
        profit_factor=D("1.4"),
        max_drawdown_pct=D("12"),
        oos_trade_count=40,
        oos_net_profit=D("2"),
        oos_expectancy_r=D("0.15"),
        oos_profit_factor=D("1.3"),
        oos_max_drawdown_pct=D("10"),
        passed=True,
        report={"gate_a": {"passed": True, "failed_reasons": []}},
    )
    repo.create(
        **common,
        strategy_name="mean_reversion",
        strategy_version="0.1.0",
        config_version="def",
        trade_count=80,
        net_profit=D("-3"),
        expectancy_r=D("-0.1"),
        profit_factor=D("0.8"),
        max_drawdown_pct=D("40"),
        oos_trade_count=20,
        oos_net_profit=D("-2"),
        oos_expectancy_r=D("-0.2"),
        oos_profit_factor=D("0.7"),
        oos_max_drawdown_pct=D("50"),
        passed=False,
        report={"gate_a": {"passed": False, "failed_reasons": ["positive_oos_net_profit"]}},
    )


# --- persistence ------------------------------------------------------------


def test_repository_latest_run_and_for_run(session: Session) -> None:
    _seed_run(session, "run1")
    repo = GateAReportRepository(session)
    assert repo.latest_run_id(bot_instance_id="opus") == "run1"
    rows = repo.for_run("run1", bot_instance_id="opus")
    assert {r.strategy_name for r in rows} == {"trend_continuation", "mean_reversion"}
    assert any(r.passed for r in rows) and any(not r.passed for r in rows)


# --- dashboard read surface -------------------------------------------------


def test_gate_a_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/gate-a").status_code == 401


def test_gate_a_empty_when_no_runs(dash: DashboardHarness) -> None:
    body = dash.client.get("/gate-a", auth=dash.auth).json()
    assert body["run_id"] is None
    assert body["strategies"] == []
    assert body["overall"] == {"passed": 0, "total": 0}


def test_gate_a_returns_latest_run(dash: DashboardHarness) -> None:
    dash.seed(_seed_run)
    body = dash.client.get("/gate-a", auth=dash.auth).json()
    assert body["run_id"] == "run1"
    assert body["symbol"] == "ETHUSDT" and body["timeframe"] == "1h"
    assert body["overall"] == {"passed": 1, "total": 2}
    by_name = {s["strategy_name"]: s for s in body["strategies"]}
    assert by_name["trend_continuation"]["passed"] is True
    assert by_name["mean_reversion"]["passed"] is False
    assert by_name["mean_reversion"]["gate_a"]["failed_reasons"] == ["positive_oos_net_profit"]
    assert by_name["trend_continuation"]["oos_profit_factor"] == "1.3"
    assert "does NOT enable" in body["note"]
