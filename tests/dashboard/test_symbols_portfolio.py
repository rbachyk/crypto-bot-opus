"""Dashboard multi-pair visibility: /symbols, /portfolio, /performance/by-symbol (P17)."""

from __future__ import annotations

from decimal import Decimal

from tests.dashboard.conftest import DashboardHarness, make_closed_trade

D = Decimal


def test_symbols_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/symbols").status_code == 401


def test_symbols_lists_only_ethusdt_enabled(dash: DashboardHarness) -> None:
    body = dash.client.get("/symbols", auth=dash.auth).json()
    by_symbol = {s["symbol"]: s for s in body}
    assert "ETHUSDT" in by_symbol
    assert by_symbol["ETHUSDT"]["enabled"] is True
    assert "live_mainnet" not in by_symbol["ETHUSDT"]["allowed_trading_modes"]
    assert "open_position_count" in by_symbol["ETHUSDT"]
    assert "realized_pnl" in by_symbol["ETHUSDT"]


def test_portfolio_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/portfolio").status_code == 401


def test_portfolio_snapshot_fields(dash: DashboardHarness) -> None:
    body = dash.client.get("/portfolio", auth=dash.auth).json()
    assert body["bot_instance_id"] == "opus"
    assert body["enabled_symbols"] == ["ETHUSDT"]
    assert body["total_open_positions"] == 0
    assert "emergency_stop_active" in body and "total_open_risk" in body


def test_performance_by_symbol_groups_trades(dash: DashboardHarness) -> None:
    dash.seed(lambda s: make_closed_trade(s, symbol="ETHUSDT", net_pnl=D("2")))
    dash.seed(lambda s: make_closed_trade(s, symbol="ETHUSDT", net_pnl=D("-1")))
    body = dash.client.get("/performance/by-symbol", auth=dash.auth).json()
    assert "ETHUSDT" in body
    assert body["ETHUSDT"]["trade_count"] == 2
    assert body["ETHUSDT"]["net_profit"] == "1"
