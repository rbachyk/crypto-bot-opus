"""SYMBOL_SELECTION wiring: seed the frozen universe, then rotate it monthly (gated by flag)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crypto_trading_bot.research import universe_state as us
from crypto_trading_bot.research.steps import StepContext, step_symbol_selection
from crypto_trading_bot.research.universe_rotation import SymbolActivity
from crypto_trading_bot.research.workflow import new_run

pytestmark = pytest.mark.unit


def _ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


def _discovery(n: int) -> dict:
    # n established USDT perps (listed 2020), volume-ranked so order is deterministic.
    insts = [
        {"symbol": "BTCUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "BTC",
         "quote_volume_24h": 9e9, "launch_time": _ms(datetime(2020, 1, 1, tzinfo=UTC))},
        {"symbol": "ETHUSDT", "status": "Trading", "quote_coin": "USDT", "base_coin": "ETH",
         "quote_volume_24h": 8e9, "launch_time": _ms(datetime(2020, 1, 1, tzinfo=UTC))},
    ]
    for i in range(n - 2):
        insts.append({
            "symbol": f"SYM{i:03d}USDT", "status": "Trading", "quote_coin": "USDT",
            "base_coin": f"SYM{i:03d}", "quote_volume_24h": float(10_000 - i),
            "launch_time": _ms(datetime(2020, 1, 1, tzinfo=UTC)),
        })
    return {"instruments": insts, "source": "public_api"}


def _ctx(tmp_path: Path, *, enabled: bool) -> StepContext:
    return StepContext(artifacts_dir=tmp_path / "runs", universe_rotation_enabled=enabled)


def _run(run_id: str, ctx: StepContext, *, start: str, end: str):
    run = new_run(run_id, datetime.now(UTC), start_date=start, end_date=end, universe_size=10)
    run_dir = ctx.artifacts_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "symbol_discovery.json").write_text(json.dumps(_discovery(20)))
    return run


class _Prog:
    def __call__(self, pct: int, msg: str) -> None:
        return None


def test_disabled_flag_leaves_no_state(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, enabled=False)
    run = _run("r0", ctx, start="2024-01-01", end="2024-02-01")
    res = step_symbol_selection(run, ctx, _Prog())
    assert res.passed is True
    assert us.load_state(us.state_path(ctx.artifacts_dir)) is None  # no rotation bookkeeping


def test_first_run_seeds_then_later_run_rotates(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, enabled=True)
    # Run 1 (January) seeds the frozen universe of 10.
    r1 = _run("r1", ctx, start="2024-01-01", end="2024-02-01")
    res1 = step_symbol_selection(r1, ctx, _Prog())
    assert res1.passed is True
    seeded = us.load_state(us.state_path(ctx.artifacts_dir))
    assert seeded is not None and len(seeded.symbols) == 10
    assert res1.summary["rotation_seeded"] is True

    # Inject activity so the bottom members are deterministic (the runner would do this; here we
    # simulate the feedback): make the last 3 non-context members the worst on every axis.
    activity = []
    for i, sym in enumerate(seeded.symbols):
        bad = i >= 7
        activity.append(SymbolActivity(
            sym, liquidity_score=0.1 if bad else 0.9,
            trade_count=0 if bad else 20, net_r=-2.0 if bad else 3.0,
        ))
    us.save_state(
        us.state_path(ctx.artifacts_dir),
        us.record_activity(seeded, activity, updated_at=datetime(2024, 2, 1, tzinfo=UTC)),
    )

    # Run 2 (March, >30 days later) must rotate the bottom 5 and write the rotation artifact.
    r2 = _run("r2", ctx, start="2024-02-01", end="2024-03-05")
    res2 = step_symbol_selection(r2, ctx, _Prog())
    assert res2.passed is True
    assert res2.summary["rotation_performed"] is True
    assert "universe_rotation" in res2.artifacts
    rotation = json.loads(
        (ctx.artifacts_dir / "r2" / "universe_rotation.json").read_text()
    )
    assert len(rotation["removed"]) == 5 and len(rotation["added"]) == 5
    assert "BTCUSDT" not in rotation["removed"] and "ETHUSDT" not in rotation["removed"]
    assert len(res2.selected_symbols) == 10  # size preserved
    assert set(rotation["removed"]).isdisjoint(set(res2.selected_symbols))


def test_rerun_same_window_does_not_rotate(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, enabled=True)
    r1 = _run("r1", ctx, start="2024-01-01", end="2024-02-01")
    first = step_symbol_selection(r1, ctx, _Prog())
    r2 = _run("r2", ctx, start="2024-01-01", end="2024-02-01")  # same window, same day
    second = step_symbol_selection(r2, ctx, _Prog())
    assert first.selected_symbols == second.selected_symbols  # frozen, reproducible
    assert "rotation_performed" not in second.summary  # not due
