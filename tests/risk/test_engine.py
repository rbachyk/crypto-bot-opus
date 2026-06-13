"""Risk engine: approvals, every rejection reason, sizing, and instance tagging."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.enums import PositionSide, RejectReason
from crypto_trading_bot.risk import (
    AccountState,
    MarketConditions,
    RiskConfig,
    RiskEngine,
    SymbolRules,
    TradeProposal,
)

D = Decimal


def _account(**over: Any) -> AccountState:
    defaults: dict[str, Any] = {
        "equity": D("100"),
        "available_balance": D("100"),
        "day_start_equity": D("100"),
        "week_start_equity": D("100"),
        "peak_equity": D("100"),
    }
    defaults.update(over)
    return AccountState(**defaults)


def good_account(**over: Any) -> AccountState:
    """A clean, well-funded ~$100 account (override individual fields as needed)."""
    return _account(**over)


def long_proposal(**over: Any) -> TradeProposal:
    defaults: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "side": PositionSide.long,
        "entry_price": D("2000"),
        "stop_loss": D("1980"),
        "take_profit": D("2040"),
        "strategy_name": "ma_trend_pullback",
    }
    defaults.update(over)
    return TradeProposal(**defaults)


def short_proposal(**over: Any) -> TradeProposal:
    defaults: dict[str, Any] = {
        "symbol": "ETHUSDT",
        "side": PositionSide.short,
        "entry_price": D("2000"),
        "stop_loss": D("2020"),
        "take_profit": D("1960"),
        "strategy_name": "ma_trend_pullback",
    }
    defaults.update(over)
    return TradeProposal(**defaults)


# --------------------------------------------------------------------- approval


def test_valid_low_risk_trade_is_approved() -> None:
    decision = RiskEngine().evaluate(long_proposal(), good_account())
    assert decision.approved is True
    assert decision.reason is None
    assert decision.approved_quantity == D("0.025000")  # 0.5% of 100 / 20 stop
    assert decision.risk_amount == D("0.500000")
    assert decision.bot_instance_id == "opus"


def test_decision_includes_instance_id_on_reject_too() -> None:
    decision = RiskEngine().evaluate(
        long_proposal(), good_account(), market=MarketConditions(emergency_stop_active=True)
    )
    assert decision.approved is False
    assert decision.bot_instance_id == "opus"
    assert decision.reason is RejectReason.emergency_stop_active


# ------------------------------------------------------------------ runtime gates


def test_emergency_stop_rejects() -> None:
    d = RiskEngine().evaluate(
        long_proposal(), good_account(), market=MarketConditions(emergency_stop_active=True)
    )
    assert d.reason is RejectReason.emergency_stop_active


def test_stale_data_rejects() -> None:
    d = RiskEngine().evaluate(
        long_proposal(), good_account(), market=MarketConditions(data_age_seconds=120.0)
    )
    assert d.reason is RejectReason.stale_data


def test_spread_too_high_rejects() -> None:
    d = RiskEngine().evaluate(
        long_proposal(), good_account(), market=MarketConditions(spread_pct=D("0.01"))
    )
    assert d.reason is RejectReason.spread_too_high


# ---------------------------------------------------------------- account limits


def test_daily_loss_limit_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(realized_pnl_today=D("-3")))
    assert d.reason is RejectReason.daily_loss_limit_reached


def test_weekly_loss_limit_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(realized_pnl_week=D("-6")))
    assert d.reason is RejectReason.weekly_loss_limit_reached


def test_total_drawdown_limit_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(equity=D("80"), peak_equity=D("100")))
    assert d.reason is RejectReason.total_drawdown_limit_reached


def test_max_consecutive_losses_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(consecutive_losses=4))
    assert d.reason is RejectReason.max_consecutive_losses_reached


def test_existing_position_conflict_rejects() -> None:
    d = RiskEngine().evaluate(
        long_proposal(), _account(open_position_symbols=frozenset({"ETHUSDT"}))
    )
    assert d.reason is RejectReason.existing_position_conflict


def test_too_many_positions_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(open_positions=1))
    assert d.reason is RejectReason.too_many_positions


# --------------------------------------------------------------- proposal checks


def test_invalid_stop_loss_rejects() -> None:
    # Stop above entry for a long is invalid.
    d = RiskEngine().evaluate(long_proposal(stop_loss=D("2010")), good_account())
    assert d.reason is RejectReason.invalid_stop_loss


def test_stop_distance_too_small_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(stop_loss=D("1999.5")), good_account())
    assert d.reason is RejectReason.stop_distance_too_small


def test_stop_distance_too_large_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(stop_loss=D("1500")), good_account())
    assert d.reason is RejectReason.stop_distance_too_large


def test_risk_too_large_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(requested_risk_pct=D("5")), good_account())
    assert d.reason is RejectReason.risk_too_large


def test_default_risk_used_when_unspecified() -> None:
    # requested_risk_pct=None -> the engine uses the configured default (0.5%).
    d = RiskEngine().evaluate(long_proposal(requested_risk_pct=None), good_account())
    assert d.approved is True
    assert d.approved_quantity == D("0.025000")


def test_explicit_zero_requested_risk_is_rejected_not_silently_defaulted() -> None:
    # Decimal('0') is falsy but NOT None: an explicit 0% must produce zero size and
    # be rejected, never silently sized at the default (regression for `or` vs `is`).
    d = RiskEngine().evaluate(long_proposal(requested_risk_pct=D("0")), good_account())
    assert d.approved is False
    assert d.reason is RejectReason.min_order_size_violates_risk


def test_excessive_leverage_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(leverage=D("5")), good_account())
    assert d.reason is RejectReason.leverage_too_high


def test_insufficient_balance_rejects() -> None:
    d = RiskEngine().evaluate(long_proposal(), _account(available_balance=D("1")))
    assert d.reason is RejectReason.insufficient_balance


def test_min_order_size_violating_risk_rejects() -> None:
    rules = SymbolRules(min_order_qty=D("1"), qty_step=D("0.01"))
    d = RiskEngine().evaluate(long_proposal(), good_account(), symbol_rules=rules)
    assert d.reason is RejectReason.min_order_size_violates_risk


# ----------------------------------------------------------- enable / disable


def test_disabled_long_rejects_long() -> None:
    d = RiskEngine(RiskConfig(enable_long=False)).evaluate(long_proposal(), good_account())
    assert d.reason is RejectReason.long_disabled


def test_disabled_short_rejects_short() -> None:
    d = RiskEngine(RiskConfig(enable_short=False)).evaluate(short_proposal(), good_account())
    assert d.reason is RejectReason.short_disabled


def test_disabled_symbol_rejects() -> None:
    cfg = RiskConfig(disabled_symbols=frozenset({"ETHUSDT"}))
    d = RiskEngine(cfg).evaluate(long_proposal(), good_account())
    assert d.reason is RejectReason.symbol_disabled


def test_symbol_not_in_allowlist_rejects() -> None:
    cfg = RiskConfig(enabled_symbols=frozenset({"BTCUSDT"}))
    d = RiskEngine(cfg).evaluate(long_proposal(), good_account())
    assert d.reason is RejectReason.symbol_disabled


def test_disabled_strategy_rejects() -> None:
    cfg = RiskConfig(disabled_strategies=frozenset({"ma_trend_pullback"}))
    d = RiskEngine(cfg).evaluate(long_proposal(), good_account())
    assert d.reason is RejectReason.strategy_disabled


# ------------------------------------------------------------------ mainnet gate


def test_mainnet_not_allowed_rejects() -> None:
    market = MarketConditions(is_mainnet=True, mainnet_trading_allowed=False)
    d = RiskEngine().evaluate(long_proposal(), good_account(), market=market)
    assert d.reason is RejectReason.mainnet_safety_check_failed


def test_mainnet_allowed_passes_gate() -> None:
    market = MarketConditions(is_mainnet=True, mainnet_trading_allowed=True)
    d = RiskEngine().evaluate(long_proposal(), good_account(), market=market)
    assert d.approved is True


# ----------------------------------------------------------- sizing behaviour


def test_short_trade_is_approved_and_sized() -> None:
    d = RiskEngine().evaluate(short_proposal(), good_account())
    assert d.approved is True
    assert d.side is PositionSide.short
    assert d.approved_quantity == D("0.025000")


def test_no_risk_escalation_after_losses() -> None:
    # Lower equity (after losses) must produce a SMALLER size — never larger.
    engine = RiskEngine()
    big = engine.evaluate(long_proposal(), _account(equity=D("100"), peak_equity=D("100")))
    # equity 90 keeps drawdown (10%) under the 15% limit, so it still approves.
    small = engine.evaluate(
        long_proposal(), _account(equity=D("90"), peak_equity=D("100"), available_balance=D("90"))
    )
    assert big.approved and small.approved
    assert big.approved_quantity is not None and small.approved_quantity is not None
    assert small.approved_quantity < big.approved_quantity


def test_leverage_caps_quantity_conservatively() -> None:
    # A tight (but valid) stop would imply a large position; sizing caps notional
    # at max leverage instead of escalating risk.
    d = RiskEngine().evaluate(long_proposal(stop_loss=D("1998")), good_account())
    assert d.approved
    assert d.notional is not None and d.notional <= D("100") * D("2")  # equity * max_leverage


def test_min_order_size_satisfied_is_approved() -> None:
    rules = SymbolRules(min_order_qty=D("0.001"), qty_step=D("0.001"))
    d = RiskEngine().evaluate(long_proposal(), good_account(), symbol_rules=rules)
    assert d.approved is True
    assert d.approved_quantity == D("0.025")


def test_rejection_carries_reason_and_detail() -> None:
    d = RiskEngine().evaluate(long_proposal(stop_loss=D("1500")), good_account())
    assert d.approved is False
    assert isinstance(d.reason, RejectReason)
    assert d.detail
    assert d.to_dict()["reason"] == "stop_distance_too_large"
