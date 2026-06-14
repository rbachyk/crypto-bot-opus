"""Authenticated operational controls mutate state and record audit events."""

from __future__ import annotations

from tests.dashboard.conftest import DashboardHarness, make_open_position


def test_pause_and_resume(dash: DashboardHarness) -> None:
    dash.client.post("/bot/pause", auth=dash.auth)
    assert dash.client.get("/status", auth=dash.auth).json()["bot_status"] == "paused"
    dash.client.post("/bot/resume", auth=dash.auth)
    assert dash.client.get("/status", auth=dash.auth).json()["bot_status"] == "active"


def test_emergency_stop_and_clear(dash: DashboardHarness) -> None:
    r = dash.client.post("/bot/emergency-stop", auth=dash.auth).json()
    assert r["emergency_stop_active"] is True
    status = dash.client.get("/status", auth=dash.auth).json()
    assert status["bot_status"] == "emergency_stop"
    assert status["emergency_stop_active"] is True

    dash.client.post("/bot/clear-emergency-stop", auth=dash.auth)
    assert dash.client.get("/status", auth=dash.auth).json()["emergency_stop_active"] is False


def test_flatten_records_request(dash: DashboardHarness) -> None:
    dash.seed(make_open_position)
    r = dash.client.post("/bot/flatten", auth=dash.auth).json()
    assert r["open_positions"] == 1
    assert "Phase 8" in r["note"]  # no real execution yet


def test_control_actions_are_audited_under_opus(dash: DashboardHarness) -> None:
    dash.client.post("/bot/pause", auth=dash.auth)
    dash.client.post("/bot/emergency-stop", auth=dash.auth)
    audit = dash.client.get("/audit", auth=dash.auth).json()
    types = {a["event_type"] for a in audit}
    assert "control_pause" in types
    assert "control_emergency_stop" in types
    assert all(a["bot_instance_id"] == "opus" for a in audit)


def test_control_state_carries_opus_instance_id(dash: DashboardHarness) -> None:
    r = dash.client.post("/bot/pause", auth=dash.auth).json()
    assert r["bot_instance_id"] == "opus"
    assert r["new_entries_paused"] is True
