"""Strategy registry + inspectable router (Phase 14).

The router selects only; it filters by enabled / regime / trading-mode / validation
status, returns an explainable no-trade when nothing is eligible, is deterministic, and
never bypasses the risk engine or contacts an exchange.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.strategies import router as router_module
from crypto_trading_bot.strategies.base import FLAT, Signal, Strategy
from crypto_trading_bot.strategies.registry import (
    StrategyEntry,
    StrategyRegistry,
    ValidationStatus,
    build_default_registry,
    modes_for_status,
)
from crypto_trading_bot.strategies.router import StrategyRouter

D = Decimal
_TS = datetime(2026, 1, 1, tzinfo=UTC)


class _Dummy(Strategy):
    """Minimal strategy for controlled registry/router tests."""

    def __init__(self, name: str, *, enabled_for_live: bool = False) -> None:
        self.name = name
        self.enabled_for_live = enabled_for_live

    @property
    def warmup(self) -> int:
        return 1

    def evaluate(self, history: Sequence[Kline]) -> Signal:
        return FLAT


def _router(*entries: StrategyEntry) -> StrategyRouter:
    return StrategyRouter(StrategyRegistry(entries), bot_instance_id="opus")


def _select(router: StrategyRouter, *, regime: str | None, mode: TradingMode):
    return router.select(regime=regime, symbol="ETHUSDT", trading_mode=mode, timestamp=_TS)


# --- registry ---------------------------------------------------------------


def test_registry_registers_strategies() -> None:
    reg = build_default_registry()
    names = [e.name for e in reg.all()]
    assert "ma_trend_pullback" in names
    assert "vol_expansion_breakout" in names
    assert "regime_trend_continuation" in names
    assert "range_mean_reversion_vwap" in names
    assert len(reg) == 4


def test_registry_rejects_duplicate_names() -> None:
    reg = StrategyRegistry([StrategyEntry(strategy=_Dummy("dup"))])
    try:
        reg.register(StrategyEntry(strategy=_Dummy("dup")))
    except ValueError as exc:
        assert "dup" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected duplicate registration to raise")


# --- enabled / regime eligibility ------------------------------------------


def test_disabled_strategy_is_not_eligible() -> None:
    r = _router(StrategyEntry(strategy=_Dummy("d"), enabled=False))
    d = _select(r, regime="trend_up", mode=TradingMode.backtest)
    assert d.chosen_strategy is None
    assert d.rejected[0].reason == "disabled"


def test_strategy_blocked_by_regime_is_not_eligible() -> None:
    r = _router(
        StrategyEntry(strategy=_Dummy("trend_only"), allowed_regimes=frozenset({"trend_up"}))
    )
    d = _select(r, regime="range", mode=TradingMode.backtest)
    assert d.chosen_strategy is None
    assert d.rejected[0].reason == "regime_not_allowed"


def test_strategy_allowed_by_regime_can_be_eligible() -> None:
    r = _router(
        StrategyEntry(strategy=_Dummy("trend_only"), allowed_regimes=frozenset({"trend_up"}))
    )
    d = _select(r, regime="trend_up", mode=TradingMode.backtest)
    assert d.chosen_strategy == "trend_only"
    assert d.eligible_strategies == ("trend_only",)


def test_no_trade_regime_blocks_all_entries() -> None:
    r = _router(StrategyEntry(strategy=_Dummy("agnostic")))
    d = _select(r, regime="no_trade", mode=TradingMode.backtest)
    assert d.chosen_strategy is None
    assert d.no_trade_reason == "no_trade_regime"
    assert d.rejected[0].reason == "regime_no_trade"


def test_insufficient_regime_data_returns_no_trade() -> None:
    r = _router(StrategyEntry(strategy=_Dummy("agnostic")))
    d = _select(r, regime=None, mode=TradingMode.backtest)
    assert d.no_trade_reason == "insufficient_regime_data"


# --- trading-mode / validation-status gating --------------------------------


def test_unvalidated_strategy_allowed_in_backtest() -> None:
    r = _router(
        StrategyEntry(strategy=_Dummy("bt"), validation_status=ValidationStatus.backtest_only)
    )
    assert _select(r, regime="trend_up", mode=TradingMode.backtest).chosen_strategy == "bt"


def test_unvalidated_strategy_rejected_in_demo() -> None:
    r = _router(
        StrategyEntry(strategy=_Dummy("bt"), validation_status=ValidationStatus.backtest_only)
    )
    d = _select(r, regime="trend_up", mode=TradingMode.bybit_demo)
    assert d.chosen_strategy is None
    assert d.rejected[0].reason == "mode_not_approved"


def test_unvalidated_strategy_rejected_in_mainnet() -> None:
    r = _router(
        StrategyEntry(strategy=_Dummy("bt"), validation_status=ValidationStatus.backtest_only)
    )
    d = _select(r, regime="trend_up", mode=TradingMode.live_mainnet)
    assert d.chosen_strategy is None
    assert d.rejected[0].reason == "mode_not_approved"


def test_only_approved_strategy_eligible_for_demo() -> None:
    approved = StrategyEntry(
        strategy=_Dummy("approved", enabled_for_live=True),
        validation_status=ValidationStatus.approved_for_demo,
    )
    unapproved = StrategyEntry(
        strategy=_Dummy("unapproved"), validation_status=ValidationStatus.backtest_only
    )
    d = _select(_router(approved, unapproved), regime="trend_up", mode=TradingMode.bybit_demo)
    assert d.chosen_strategy == "approved"
    assert {r.name: r.reason for r in d.rejected} == {"unapproved": "mode_not_approved"}


def test_demo_requires_enabled_for_live_flag() -> None:
    # approved_for_demo status but the strategy's own live flag is off -> rejected.
    entry = StrategyEntry(
        strategy=_Dummy("approved_no_flag", enabled_for_live=False),
        validation_status=ValidationStatus.approved_for_demo,
    )
    d = _select(_router(entry), regime="trend_up", mode=TradingMode.bybit_demo)
    assert d.chosen_strategy is None
    assert d.rejected[0].reason == "not_enabled_for_live"


def test_default_candidates_never_selectable_outside_backtest() -> None:
    r = StrategyRouter(build_default_registry(), bot_instance_id="opus")
    for mode in (
        TradingMode.paper,
        TradingMode.shadow,
        TradingMode.bybit_demo,
        TradingMode.live_mainnet,
    ):
        d = _select(r, regime="trend_up", mode=mode)
        assert d.chosen_strategy is None, mode
        # Trend-eligible candidates fail the mode gate; the range-only mean-reversion
        # challenger additionally fails the regime gate in trend_up.
        assert all(
            rej.reason in {"mode_not_approved", "regime_not_allowed"} for rej in d.rejected
        )


def test_mode_policy_is_conservative() -> None:
    assert modes_for_status(ValidationStatus.backtest_only) == frozenset({TradingMode.backtest})
    assert TradingMode.live_mainnet not in modes_for_status(ValidationStatus.approved_for_demo)
    assert TradingMode.live_mainnet in modes_for_status(ValidationStatus.approved_for_mainnet)
    assert modes_for_status(ValidationStatus.disabled) == frozenset()


# --- selection policy / determinism / metadata ------------------------------


def test_priority_respected_when_multiple_eligible() -> None:
    low = StrategyEntry(strategy=_Dummy("low"), priority=1)
    high = StrategyEntry(strategy=_Dummy("high"), priority=99)
    d = _select(_router(low, high), regime="trend_up", mode=TradingMode.backtest)
    assert d.chosen_strategy == "high"
    assert set(d.eligible_strategies) == {"low", "high"}


def test_router_includes_chosen_metadata() -> None:
    d = _select(
        _router(StrategyEntry(strategy=_Dummy("s"))), regime="trend_up", mode=TradingMode.backtest
    )
    assert d.chosen_strategy == "s"
    assert d.chosen_version is not None
    assert d.chosen_config_version is not None
    assert d.chosen_validation_status == "backtest_only"


def test_router_output_is_deterministic() -> None:
    r = _router(StrategyEntry(strategy=_Dummy("a")), StrategyEntry(strategy=_Dummy("b")))
    assert (
        _select(r, regime="trend_up", mode=TradingMode.backtest).to_dict()
        == _select(r, regime="trend_up", mode=TradingMode.backtest).to_dict()
    )


def test_rejections_carry_reason_codes_and_versions() -> None:
    d = _select(
        _router(StrategyEntry(strategy=_Dummy("x"), enabled=False)),
        regime="trend_up",
        mode=TradingMode.backtest,
    )
    rej = d.rejected[0].to_dict()
    assert rej["reason"] == "disabled" and rej["name"] == "x"
    assert "config_version" in rej and "validation_status" in rej


def test_no_strategies_registered_returns_no_trade() -> None:
    d = _select(_router(), regime="trend_up", mode=TradingMode.backtest)
    assert d.no_trade_reason == "no_strategies_registered"


def test_champion_challenger_metadata_represented() -> None:
    reg = build_default_registry()
    meta = {e.name: e.metadata() for e in reg.all()}
    assert meta["vol_expansion_breakout"]["is_challenger"] is True
    assert meta["regime_trend_continuation"]["is_challenger"] is True
    assert all("promotion_blocked_reason" in m for m in meta.values())


# --- separation of concerns -------------------------------------------------


def test_router_does_not_import_exchange_or_execution() -> None:
    # Parse the actual imports (not the prose docstring) and assert the router pulls in
    # no exchange / execution / network module — it selects, it never places orders.
    tree = ast.parse(inspect.getsource(router_module))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    banned = ("exchange", "execution", "requests", "httpx", "aiohttp", "socket")
    offenders = [m for m in imported if any(b in m for b in banned)]
    assert offenders == [], offenders


def test_router_selection_does_not_bypass_risk_engine() -> None:
    # The router selects a strategy; a selected proposal must still pass through the
    # deterministic risk engine, which can veto it (e.g. emergency stop).
    from crypto_trading_bot.risk.engine import RiskEngine
    from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
    from crypto_trading_bot.strategies.base import SignalType

    d = _select(
        StrategyRouter(build_default_registry()), regime="trend_up", mode=TradingMode.backtest
    )
    assert d.chosen_strategy is not None  # router made a selection
    # A representative entry proposal from the selected family is still risk-gated.
    sig = Signal(SignalType.long, stop_loss=D("95"), take_profit=D("110"))
    proposal = TradeProposal.from_signal(sig, symbol="ETHUSDT", entry_price=D("100"))
    account = AccountState(
        equity=D("100"),
        available_balance=D("100"),
        realized_pnl_today=D("0"),
        realized_pnl_week=D("0"),
        day_start_equity=D("100"),
        week_start_equity=D("100"),
        peak_equity=D("100"),
        consecutive_losses=0,
        open_positions=0,
    )
    decision = RiskEngine().evaluate(
        proposal, account, market=MarketConditions(emergency_stop_active=True)
    )
    assert decision.approved is False
    assert decision.reason is not None and decision.reason.value == "emergency_stop_active"
