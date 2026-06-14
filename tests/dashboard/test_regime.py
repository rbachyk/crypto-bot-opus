"""Dashboard regime surface: /regime, /performance/by-regime, status field."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import MarketKline
from crypto_trading_bot.domain.market_data import utc_from_millis
from tests.dashboard.conftest import DashboardHarness, make_closed_trade

D = Decimal
MIN = 60_000


def _seed_trend_klines(session: Session, n: int = 30) -> None:
    for i in range(n):
        c = 100 + i * 0.5
        session.add(
            MarketKline(
                bot_instance_id="opus",
                exchange="bybit",
                symbol="ETHUSDT",
                timeframe="1m",
                open_time=utc_from_millis(i * MIN),
                close_time=utc_from_millis(i * MIN + MIN),
                open=D(str(c)),
                high=D(str(c + 0.05)),
                low=D(str(c - 0.05)),
                close=D(str(c + 0.05)),
                volume=D("10"),
            )
        )


def test_regime_endpoint_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/regime").status_code == 401


def test_regime_endpoint_none_without_data(dash: DashboardHarness) -> None:
    assert dash.client.get("/regime", auth=dash.auth).json() is None


def test_regime_endpoint_classifies_trend(dash: DashboardHarness) -> None:
    dash.seed(_seed_trend_klines)
    body = dash.client.get("/regime", auth=dash.auth).json()
    assert body["regime"] == "trend_up"
    assert body["is_tradeable"] is True
    assert body["reason_codes"]  # explained
    assert "trend_strength" in body["features"]


def test_status_current_regime_reflects_data(dash: DashboardHarness) -> None:
    dash.seed(_seed_trend_klines)
    body = dash.client.get("/status", auth=dash.auth).json()
    assert body["current_regime"] == "trend_up"
    assert body["regime_snapshot"]["regime"] == "trend_up"


def test_performance_by_regime_groups_trades(dash: DashboardHarness) -> None:
    dash.seed(lambda s: make_closed_trade(s, regime="trend_up", net_pnl=D("3")))
    dash.seed(lambda s: make_closed_trade(s, regime="range", net_pnl=D("-1")))
    dash.seed(lambda s: make_closed_trade(s, net_pnl=D("2")))  # regime NULL -> "unknown"
    body = dash.client.get("/performance/by-regime", auth=dash.auth).json()
    assert set(body) == {"trend_up", "range", "unknown"}
    assert body["trend_up"]["trade_count"] == 1
    assert body["trend_up"]["net_profit"] == "3"
