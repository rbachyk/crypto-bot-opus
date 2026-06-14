"""Authentication: health is public; everything else requires valid credentials."""

from __future__ import annotations

from tests.dashboard.conftest import DashboardHarness

_PROTECTED_GET = [
    "/status",
    "/config",
    "/positions",
    "/orders",
    "/fills",
    "/trades",
    "/signals",
    "/decisions",
    "/performance/summary",
    "/performance/equity-curve",
    "/performance/drawdown",
    "/logs/recent",
    "/audit",
    "/",
]

_PROTECTED_POST = [
    "/bot/pause",
    "/bot/resume",
    "/bot/emergency-stop",
    "/bot/clear-emergency-stop",
    "/bot/flatten",
]


def test_health_is_public(dash: DashboardHarness) -> None:
    r = dash.client.get("/health")
    assert r.status_code == 200
    assert r.json()["bot_instance_id"] == "opus"


def test_protected_get_routes_require_auth(dash: DashboardHarness) -> None:
    for path in _PROTECTED_GET:
        assert dash.client.get(path).status_code == 401, path
        assert dash.client.get(path, auth=dash.auth).status_code == 200, path


def test_control_routes_require_auth(dash: DashboardHarness) -> None:
    for path in _PROTECTED_POST:
        assert dash.client.post(path).status_code == 401, path
        assert dash.client.post(path, auth=dash.auth).status_code == 200, path


def test_bad_credentials_rejected(dash: DashboardHarness) -> None:
    assert dash.client.get("/status", auth=("admin", "wrong")).status_code == 401
    assert dash.client.get("/status", auth=("intruder", "secret")).status_code == 401


def test_401_sets_www_authenticate_header(dash: DashboardHarness) -> None:
    assert dash.client.get("/status").headers.get("WWW-Authenticate") == "Basic"
