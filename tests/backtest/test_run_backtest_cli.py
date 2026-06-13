"""run_backtest CLI: graceful error handling and a fixture-path end-to-end run."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_backtest.py"


def _load_cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_backtest_cli", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_fixture_file_exits_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    cli = _load_cli()
    rc = cli.main(["--source", "fixture", "--fixture-file", "/nope/does-not-exist.json"])
    assert rc == 2
    assert "not found" in capsys.readouterr().err.lower()


def test_fixture_path_runs_backtest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = [
        {
            "symbol": "ETHUSDT",
            "timeframe": "1m",
            "open_time": i * 60_000,
            "open": str(100 + i),
            "high": str(105 + i),
            "low": str(95 + i),
            "close": str(100 + i),
            "volume": "1",
        }
        for i in range(8)
    ]
    fixture = tmp_path / "candles.json"
    fixture.write_text(json.dumps(rows))

    cli = _load_cli()
    rc = cli.main(
        [
            "--source",
            "fixture",
            "--fixture-file",
            str(fixture),
            "--fast-period",
            "2",
            "--slow-period",
            "4",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["candle_count"] == 8
    assert out["symbol"] == "ETHUSDT"
