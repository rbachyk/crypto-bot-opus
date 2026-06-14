"""The deployment env template must contain placeholders only (no real secrets)."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

_SECRET_KEYS = {
    "BYBIT_API_KEY",
    "BYBIT_API_SECRET",
    "BYBIT_DEMO_API_KEY",
    "BYBIT_DEMO_API_SECRET",
    "DASHBOARD_AUTH_PASSWORD",
    "DASHBOARD_AUTH_PASSWORD_HASH",
    "POSTGRES_PASSWORD",
    "MAINNET_ACKNOWLEDGEMENT",
}


def _parse_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out


def test_env_opus_template_exists_and_has_empty_secrets() -> None:
    env = _parse_env(_ROOT / ".env.opus.example")
    for key in _SECRET_KEYS:
        assert env.get(key, "") == "", f"{key} must be an empty placeholder in the template"


def test_env_opus_template_is_safe_by_default() -> None:
    env = _parse_env(_ROOT / ".env.opus.example")
    assert env["ENABLE_MAINNET_TRADING"] == "false"
    assert env["DASHBOARD_AUTH_ENABLED"] == "true"
    assert env["BOT_INSTANCE_ID"] == "opus"
    assert env["ORDER_CLIENT_ID_PREFIX"] == "CBOT_OPUS"
    assert env["API_PORT"] == "8003"
    assert env["DASHBOARD_PORT"] == "8503"
    assert env["PUBLIC_DASHBOARD_URL"] == "https://crypto-bot-opus.datonum.com"
    assert env["BYBIT_DEMO_BASE_URL"] == "https://api-demo.bybit.com"


def test_main_env_example_also_has_empty_secrets() -> None:
    env = _parse_env(_ROOT / ".env.example")
    for key in _SECRET_KEYS:
        if key in env:
            assert env[key] == "", f"{key} must be an empty placeholder in .env.example"
