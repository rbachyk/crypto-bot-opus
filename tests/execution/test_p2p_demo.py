"""P2P - canonical demo execution path (gated, disabled by default, no real orders).

Verifies the mandated path candidate -> PortfolioRiskManager -> DemoExecutionAdapter with an
in-memory fake adapter (no network, no keys, no real orders). Every hard gate blocks, demo is
disabled by default, dry-run is the default even when gated, and mainnet is never permitted.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_trading_bot.domain.enums import Environment, PositionSide, TradingMode
from crypto_trading_bot.execution.canonical_demo_runner import CanonicalDemoRunner
from crypto_trading_bot.execution.demo_execution_adapter import FakeDemoExecutionAdapter
from crypto_trading_bot.execution.demo_gates import DemoGateResult, evaluate_demo_gates
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskConfig, PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import AccountState
from crypto_trading_bot.safety.ownership import OrderOwnershipError
from crypto_trading_bot.signals.candidates import CandidateSignal, ScoreComponents
from crypto_trading_bot.strategies.base import SignalType

pytestmark = pytest.mark.unit
_D = Decimal
_T = datetime(2024, 1, 1, tzinfo=UTC)
_TEMPLATE = Path("src/crypto_trading_bot/dashboard/templates/index.html")

_GOOD_GATE_KW = dict(
    trading_mode=TradingMode.bybit_demo, environment=Environment.demo,
    enable_demo_trading=True, has_demo_credentials=True, order_client_id_prefix="CBOT_OPUS",
    bot_instance_id="opus", emergency_stop_active=False, gate_c_passed=True,
    universe_demo_eligible=True,
)


def _candidate(symbol: str = "BTCUSDT", direction: SignalType = SignalType.long) -> CandidateSignal:
    return CandidateSignal(
        candidate_id=f"cand-{symbol}", timestamp=_T, symbol=symbol, strategy_module="rs_pullback",
        direction=direction, entry_reference_price=_D("100"), stop_loss=_D("99"),
        take_profit=_D("103"), planned_rr=_D("3"), components=ScoreComponents(),
    )


def _demo_manager(symbols: list[str]) -> PortfolioRiskManager:
    reg = build_symbol_registry(symbols=symbols)
    modes = frozenset({TradingMode.bybit_demo})
    for s in symbols:
        cfg = reg.get(s)
        if cfg is not None:
            reg.upsert(replace(cfg, enabled=True, allowed_trading_modes=modes))
    return PortfolioRiskManager(
        reg, engine=RiskEngine(RiskConfig(max_open_positions=9)),
        config=PortfolioRiskConfig(
            max_total_positions=9, max_total_open_positions=9,
            max_total_risk_pct=_D("9"), max_correlated_risk_pct=_D("9"),
        ),
    )


def _runner(*, gates: DemoGateResult | None = None, place: bool = False, event_sink=None):  # type: ignore[no-untyped-def]
    return CanonicalDemoRunner(
        adapter=FakeDemoExecutionAdapter(), manager=_demo_manager(["BTCUSDT", "ETHUSDT"]),
        gates=gates or evaluate_demo_gates(**_GOOD_GATE_KW), place=place, event_sink=event_sink,
    )


def _account() -> AccountState:
    return AccountState.fresh(_D("100000"))


# --- canonical path ---------------------------------------------------------


def test_canonical_path_places_demo_order_when_gated_and_place_true() -> None:
    runner = _runner(place=True)
    result = runner.run([_candidate()], account=_account())
    assert result.gates_allowed is True and result.placed == 1
    order = runner.adapter.placed_orders[0]  # type: ignore[attr-defined]
    assert order["symbol"] == "BTCUSDT" and order["side"] == "long"
    assert order["stop_loss"] == _D("99") and order["take_profit"] == _D("103")
    assert order["client_order_id"].startswith("CBOT_OPUS")
    assert result.to_dict()["mainnet"] is False


def test_dry_run_is_default_and_places_nothing() -> None:
    runner = _runner(place=False)  # default
    result = runner.run([_candidate()], account=_account())
    assert result.placed == 0 and result.approved == 1
    assert runner.adapter.placed_orders == []  # type: ignore[attr-defined]
    assert result.results[0].action == "dry_run"


def test_risk_rejection_places_no_order() -> None:
    # A candidate for a symbol the demo manager does not allow -> risk rejects -> no order.
    runner = _runner(place=True)
    result = runner.run([_candidate(symbol="DOGEUSDT")], account=_account())
    assert result.placed == 0 and result.rejected == 1
    assert runner.adapter.placed_orders == []  # type: ignore[attr-defined]


# --- gates: disabled by default + each blocker ------------------------------


def test_demo_disabled_by_default_blocks_and_emits_locked() -> None:
    class _Sink:
        def __init__(self) -> None:
            self.types: list[str] = []

        def emit(self, event_type: str, **payload: object) -> None:
            self.types.append(event_type)

    sink = _Sink()
    gates = evaluate_demo_gates(**{**_GOOD_GATE_KW, "enable_demo_trading": False})
    assert gates.allowed is False and "demo_trading_disabled" in gates.blockers
    runner = _runner(gates=gates, place=True, event_sink=sink)
    result = runner.run([_candidate()], account=_account())
    assert result.gates_allowed is False and result.placed == 0
    assert runner.adapter.placed_orders == []  # type: ignore[attr-defined]
    assert "demo.runner.locked" in sink.types


@pytest.mark.parametrize(
    ("override", "blocker"),
    [
        ({"environment": Environment.mainnet}, "mainnet_not_allowed_on_demo_path"),
        ({"trading_mode": TradingMode.live_mainnet}, "mainnet_not_allowed_on_demo_path"),
        ({"trading_mode": TradingMode.paper}, "trading_mode_not_bybit_demo:paper"),
        ({"has_demo_credentials": False}, "demo_credentials_missing"),
        ({"order_client_id_prefix": "CBOT_CODEX"}, "foreign_order_client_prefix"),
        ({"order_client_id_prefix": "FOO"}, "order_client_prefix_not_cbot_opus"),
        ({"bot_instance_id": ""}, "bot_instance_id_missing"),
        ({"emergency_stop_active": True}, "emergency_stop_active"),
        ({"gate_c_passed": False}, "gate_c_not_passed"),
        ({"universe_demo_eligible": False}, "universe_not_demo_live_eligible"),
    ],
)
def test_each_demo_gate_blocks(override: dict, blocker: str) -> None:
    gates = evaluate_demo_gates(**{**_GOOD_GATE_KW, **override})
    assert gates.allowed is False and blocker in gates.blockers


def test_all_gates_pass_only_when_everything_is_right() -> None:
    assert evaluate_demo_gates(**_GOOD_GATE_KW).allowed is True


# --- adapter ownership ------------------------------------------------------


def test_fake_adapter_rejects_foreign_prefix_order() -> None:
    adapter = FakeDemoExecutionAdapter()
    with pytest.raises(OrderOwnershipError):
        adapter.place_order(
            symbol="BTCUSDT", side=PositionSide.long, qty=_D("1"),
            client_order_id="CBOT_CODEX-deadbeef",
        )


def test_demo_runner_emits_lifecycle_events() -> None:
    class _Sink:
        def __init__(self) -> None:
            self.types: list[str] = []

        def emit(self, event_type: str, **payload: object) -> None:
            self.types.append(event_type)

    sink = _Sink()
    _runner(place=False, event_sink=sink).run([_candidate()], account=_account())
    assert "demo.runner.started" in sink.types and "demo.runner.completed" in sink.types


# --- safety -----------------------------------------------------------------


def test_canonical_runner_uses_adapter_protocol_not_the_real_client() -> None:
    import crypto_trading_bot.execution.canonical_demo_runner as runner_mod
    import crypto_trading_bot.execution.demo_gates as gates_mod

    runner_src = Path(runner_mod.__file__).read_text()  # type: ignore[arg-type]
    # The runner depends on the adapter protocol, never the concrete Bybit demo client.
    assert "BybitDemoExecutionClient" not in runner_src
    assert "exchange.bybit.demo" not in runner_src
    assert "live_mainnet" in Path(gates_mod.__file__).read_text()  # mainnet explicitly refused


def test_dashboard_shows_demo_readiness_locked() -> None:
    html = _TEMPLATE.read_text()
    assert 'id="wf-demo-readiness"' in html and "demo-readiness" in html
    assert "test orders only" in html


def test_demo_readiness_endpoint_is_locked_by_default(tmp_path: Path) -> None:
    from alembic import command
    from starlette.testclient import TestClient

    from crypto_trading_bot.dashboard.app import create_app
    from crypto_trading_bot.dashboard.events import EventBus
    from crypto_trading_bot.db.session import Database
    from crypto_trading_bot.research.service import ResearchWorkflowService
    from crypto_trading_bot.research.steps import StepContext
    from tests.conftest import alembic_config, make_settings

    url = f"sqlite:///{tmp_path / 'demo.db'}"
    command.upgrade(alembic_config(url), "head")
    db = Database(url)
    settings = make_settings(dashboard_auth_password="secret")  # demo disabled by default
    research = ResearchWorkflowService(
        db, artifacts_dir=tmp_path / "runs",
        context=StepContext(artifacts_dir=tmp_path / "runs", allow_synthetic_download=True),
        inline_jobs=True, required_universe_size=2, historical_root=tmp_path / "hist",
        event_sink=EventBus(),
    )
    client = TestClient(create_app(settings, database=db, research_service=research))
    auth = ("admin", "secret")
    run_id = client.post("/api/research/workflows", auth=auth).json()["run_id"]
    body = client.get(
        f"/api/research/workflows/{run_id}/demo-readiness", auth=auth
    ).json()
    assert body["demo_locked"] is True and body["mainnet"] is False
    assert "demo_trading_disabled" in body["demo_gates"]["blockers"]
    db.dispose()
