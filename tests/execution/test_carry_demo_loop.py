"""Demo carry loop guards: refuses to run without demo creds / wrong trading mode (no network)."""

from __future__ import annotations

from pathlib import Path

from scripts.run_carry_demo_loop import main


def _write_env(tmp_path: Path, body: str) -> str:
    f = tmp_path / "env"
    f.write_text(body)
    return str(f)


def test_refuses_without_demo_credentials(tmp_path: Path) -> None:
    # development/backtest with no demo keys → guarded exit, no network touched.
    env = _write_env(
        tmp_path,
        "ENVIRONMENT=development\nTRADING_MODE=backtest\nBOT_INSTANCE_ID=opus\n"
        "ORDER_CLIENT_ID_PREFIX=CBOT_OPUS\n",
    )
    assert main(["--env-file", env]) == 2


def test_refuses_when_mode_not_bybit_demo(tmp_path: Path) -> None:
    # Demo creds present but mode is not bybit_demo → still refused.
    env = _write_env(
        tmp_path,
        "ENVIRONMENT=development\nTRADING_MODE=backtest\nBOT_INSTANCE_ID=opus\n"
        "ORDER_CLIENT_ID_PREFIX=CBOT_OPUS\n"
        "BYBIT_DEMO_API_KEY=demo-key\nBYBIT_DEMO_API_SECRET=demo-secret\n",
    )
    assert main(["--env-file", env]) == 2
