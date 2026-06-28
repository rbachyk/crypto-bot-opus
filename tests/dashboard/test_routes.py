"""Read routes: status fields, config secret hygiene, listings, HTML page."""

from __future__ import annotations

from sqlalchemy.orm import Session

from tests.dashboard.conftest import DashboardHarness, make_closed_trade, make_open_position

_REQUIRED_STATUS_FIELDS = [
    "bot_status",
    "bot_instance_id",
    "environment",
    "trading_mode",
    "exchange",
    "active_symbols",
    "current_positions",
    "current_equity",
    "realized_pnl",
    "unrealized_pnl",
    "daily_pnl",
    "weekly_pnl",
    "open_risk",
    "active_strategy",
    "strategy_version",
    "current_regime",
    "last_decision",
    "last_data_timestamp",
    "risk_state",
    "emergency_stop_active",
]


def test_status_has_all_required_fields(dash: DashboardHarness) -> None:
    body = dash.client.get("/status", auth=dash.auth).json()
    for field in _REQUIRED_STATUS_FIELDS:
        assert field in body, field
    assert body["bot_instance_id"] == "opus"
    assert body["exchange"] == "bybit"
    assert body["active_symbols"] == ["ETHUSDT"]
    assert body["bot_status"] == "active"


def test_config_exposes_no_secrets(dash: DashboardHarness) -> None:
    text = dash.client.get("/config", auth=dash.auth).text
    body = dash.client.get("/config", auth=dash.auth).json()
    # No secret-bearing keys (quoted, so the safe boolean `has_database_url` is fine).
    for key in (
        '"bybit_api_key"',
        '"bybit_api_secret"',
        '"dashboard_auth_password"',
        '"dashboard_auth_password_hash"',
        '"database_url"',
        '"mainnet_acknowledgement"',
    ):
        assert key not in text
    assert "secret" not in text  # the dashboard password value never leaks
    # The public URL setting is exposed.
    assert body["public_dashboard_url"] == "https://crypto-bot-opus.datonum.com"
    assert body["api_port"] == 8003
    assert body["dashboard_port"] == 8503


def test_open_positions_reflected_in_status(dash: DashboardHarness) -> None:
    dash.seed(make_open_position)
    body = dash.client.get("/status", auth=dash.auth).json()
    assert body["open_position_count"] == 1
    assert len(body["current_positions"]) == 1

    positions = dash.client.get("/positions?open_only=true", auth=dash.auth).json()
    assert len(positions) == 1
    assert positions[0]["bot_instance_id"] == "opus"


def test_realized_pnl_aggregates_closed_trades(dash: DashboardHarness) -> None:
    def seed(session: Session) -> None:
        make_closed_trade(session, net_pnl="20")
        make_closed_trade(session, net_pnl="-5")

    dash.seed(seed)
    body = dash.client.get("/status", auth=dash.auth).json()
    assert body["realized_pnl"] == "15"


def test_list_routes_return_seeded_rows(dash: DashboardHarness) -> None:
    dash.seed(make_closed_trade)
    assert len(dash.client.get("/trades", auth=dash.auth).json()) == 1
    # Empty listings are valid (no error).
    for path in ("/orders", "/fills", "/signals", "/decisions", "/audit", "/logs/recent"):
        assert isinstance(dash.client.get(path, auth=dash.auth).json(), list)


def test_index_html_renders(dash: DashboardHarness) -> None:
    r = dash.client.get("/", auth=dash.auth)
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "crypto-trading-bot" in r.text
    assert "crypto-bot-opus.datonum.com" in r.text  # public URL rendered
    # The backtest trade-metrics panel + its mobile-responsive layout are present.
    assert 'id="p-backtest"' in r.text and 'data-page="backtest"' in r.text
    assert "@media (max-width:820px)" in r.text  # responsive breakpoint (sidebar -> top nav)
