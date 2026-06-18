"""Deployment-safety checks on docker-compose.yml and the Dockerfile.

These guard the non-negotiable VPS rules: host ports bound to 127.0.0.1 only,
PostgreSQL not published, persistent volume, healthchecks, and restart policies.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[2]


def _compose() -> dict[str, Any]:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text())


def test_project_name_is_opus() -> None:
    assert _compose()["name"] == "crypto_bot_opus"


def test_all_published_ports_bind_localhost_only() -> None:
    compose = _compose()
    published = 0
    for name, svc in compose["services"].items():
        for entry in svc.get("ports", []):
            assert isinstance(entry, str), f"{name}: use short 'HOST_IP:host:container' string form"
            parts = entry.split(":")
            # Must be HOST_IP:HOST_PORT:CONTAINER_PORT with HOST_IP == 127.0.0.1.
            assert len(parts) == 3, f"{name}: port {entry!r} is not bound to a host IP"
            assert parts[0] == "127.0.0.1", f"{name}: port {entry!r} is NOT localhost-only"
            published += 1
    assert published >= 1  # at least the dashboard is published


def test_postgres_is_not_published_to_host() -> None:
    pg = _compose()["services"]["postgres"]
    assert "ports" not in pg or pg["ports"] == []


def test_postgres_has_persistent_volume_and_healthcheck() -> None:
    compose = _compose()
    pg = compose["services"]["postgres"]
    assert "pgdata" in compose["volumes"]
    assert any(str(v).startswith("pgdata:") for v in pg["volumes"])
    assert "healthcheck" in pg


def test_dashboard_has_healthcheck_restart_and_deps() -> None:
    dash = _compose()["services"]["dashboard"]
    assert dash["restart"] == "unless-stopped"
    assert "healthcheck" in dash
    assert "postgres" in dash["depends_on"]
    assert "migrate" in dash["depends_on"]
    # Bound localhost-only.
    assert dash["ports"] == ["127.0.0.1:8503:8503"]


def test_migrate_runs_alembic_upgrade_and_does_not_restart() -> None:
    migrate = _compose()["services"]["migrate"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["restart"] == "no"


def test_compose_has_no_hardcoded_secrets() -> None:
    text = (_ROOT / "docker-compose.yml").read_text()
    # Password must come from the environment, never be hardcoded.
    assert "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD" in text
    assert "POSTGRES_PASSWORD: changeme" not in text.lower()


def test_dockerfile_runs_as_non_root() -> None:
    dockerfile = (_ROOT / "Dockerfile").read_text()
    assert "USER appuser" in dockerfile


def test_tools_service_is_profile_gated_internal_and_unpublished() -> None:
    # The on-demand `tools` runner must not start with `up`, must not publish a host
    # port, must talk to the INTERNAL postgres, and must mount local CSVs read-only.
    tools = _compose()["services"]["tools"]
    assert tools.get("profiles") == ["tools"]  # not started by `up`
    assert "ports" not in tools or tools["ports"] == []  # no host port
    assert "@postgres:5432/" in tools["environment"]["DATABASE_URL"]  # internal network
    assert any(str(v).startswith("./data:") and ":ro" in str(v) for v in tools["volumes"])
