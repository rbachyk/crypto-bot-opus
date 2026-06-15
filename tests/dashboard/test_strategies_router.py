"""Dashboard visibility for the Phase 14 registry + router (read-only, auth'd)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from crypto_trading_bot.db.models import MarketKline
from crypto_trading_bot.domain.market_data import utc_from_millis
from tests.dashboard.conftest import DashboardHarness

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


# --- /models (Phase 16) -----------------------------------------------------


def test_models_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/models").status_code == 401


def test_models_lists_registry_with_no_demo_live_approval(dash: DashboardHarness) -> None:
    body = dash.client.get("/models", auth=dash.auth).json()
    assert body and any(m["name"] == "baseline_heuristic" for m in body)
    for m in body:
        assert m["status"] in {"candidate", "challenger"}
        assert "bybit_demo" not in m["allowed_trading_modes"]
        assert "live_mainnet" not in m["allowed_trading_modes"]
        assert "feature_set_version" in m and "label_def_version" in m


# --- /strategies ------------------------------------------------------------


def test_strategies_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/strategies").status_code == 401


def test_strategies_lists_registry_metadata(dash: DashboardHarness) -> None:
    body = dash.client.get("/strategies", auth=dash.auth).json()
    names = {s["name"] for s in body}
    assert {"ma_trend_pullback", "vol_expansion_breakout", "regime_trend_continuation"} <= names
    entry = next(s for s in body if s["name"] == "vol_expansion_breakout")
    assert entry["validation_status"] == "backtest_only"
    assert entry["enabled_for_live"] is False
    assert entry["is_challenger"] is True
    assert "config_version" in entry and "allowed_regimes" in entry


# --- /router ----------------------------------------------------------------


def test_router_requires_auth(dash: DashboardHarness) -> None:
    assert dash.client.get("/router").status_code == 401


def test_router_no_data_is_insufficient_regime(dash: DashboardHarness) -> None:
    body = dash.client.get("/router", auth=dash.auth).json()
    assert body["chosen_strategy"] is None
    assert body["no_trade_reason"] == "insufficient_regime_data"
    assert body["bot_instance_id"] == "opus"


def test_router_in_paper_mode_does_not_select_unvalidated_candidates(
    dash: DashboardHarness,
) -> None:
    # Default test settings run in PAPER mode; the backtest-only candidates must NOT be
    # selectable even when the regime is tradeable — the router enforces the gate.
    dash.seed(_seed_trend_klines)
    body = dash.client.get("/router", auth=dash.auth).json()
    assert body["regime"] == "trend_up"
    assert body["trading_mode"] == "paper"
    assert body["chosen_strategy"] is None
    assert body["no_trade_reason"] == "no_eligible_strategy"
    # Nothing is selectable: backtest-only candidates fail the mode gate; the range-only
    # mean-reversion challenger additionally fails the regime gate in trend_up.
    assert all(
        r["reason"] in {"mode_not_approved", "regime_not_allowed"} for r in body["rejected"]
    )
