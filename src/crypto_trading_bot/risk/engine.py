"""Deterministic risk engine — final authority over trade proposals.

The engine evaluates a :class:`TradeProposal` against account state, market
conditions, and (optional) exchange symbol rules, and returns an explainable
:class:`RiskDecision`. It is pure and deterministic (no I/O, no randomness): the
same inputs always yield the same decision.

Design guarantees:

* **Final authority.** Strategies/ML may propose; this engine decides. A rejected
  proposal is never traded — the bot prefers *no trade* over violating risk.
* **Risk-at-stop sizing.** Quantity is sized so the loss at the stop equals a fixed
  fraction of *current* equity (anti-martingale: smaller after losses, never larger).
* **No escalation.** No martingale, revenge trading, averaging down, grid, or
  leverage escalation. Minimum-order-size shortfalls cause *rejection*, never a risk
  increase.
* Every decision carries ``bot_instance_id`` and a clear reason code on rejection.

Checks run in a fixed, most-critical-first order; the first failure is returned.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Any

from crypto_trading_bot.domain.enums import PositionSide, RejectReason
from crypto_trading_bot.risk.config import RiskConfig
from crypto_trading_bot.risk.models import (
    AccountState,
    CarryRiskProposal,
    MarketConditions,
    RiskDecision,
    SymbolRules,
    TradeProposal,
)

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


class RiskEngine:
    def __init__(self, config: RiskConfig | None = None, *, bot_instance_id: str = "opus") -> None:
        self.config = config or RiskConfig()
        self.bot_instance_id = bot_instance_id

    @classmethod
    def from_settings(cls, settings: Any, **config_overrides: Any) -> RiskEngine:
        return cls(
            config=RiskConfig.from_settings(settings, **config_overrides),
            bot_instance_id=settings.bot_instance_id,
        )

    # ------------------------------------------------------------------ api
    def evaluate(
        self,
        proposal: TradeProposal,
        account: AccountState,
        *,
        market: MarketConditions | None = None,
        symbol_rules: SymbolRules | None = None,
    ) -> RiskDecision:
        cfg = self.config
        market = market or MarketConditions()

        # --- 1-4. Shared runtime + portfolio gates (apply to all strategies) ---
        common = self._common_gates(proposal.symbol, proposal.strategy_name, account, market)
        if common is not None:
            return self._reject(proposal, *common)

        # --- side permissions (directional only) --------------------------
        if proposal.side == PositionSide.long and not cfg.enable_long:
            return self._reject(proposal, RejectReason.long_disabled, "long entries disabled")
        if proposal.side == PositionSide.short and not cfg.enable_short:
            return self._reject(proposal, RejectReason.short_disabled, "short entries disabled")

        # --- 5. Proposal structure: stop validity & distance --------------
        entry = proposal.entry_price
        stop = proposal.stop_loss
        if entry <= 0 or stop <= 0 or not self._stop_on_correct_side(proposal):
            return self._reject(proposal, RejectReason.invalid_stop_loss, "invalid stop loss")
        stop_distance = abs(entry - stop)
        stop_distance_pct = stop_distance / entry
        if stop_distance_pct < cfg.min_stop_distance_pct:
            return self._reject(proposal, RejectReason.stop_distance_too_small, "stop too tight")
        if stop_distance_pct > cfg.max_stop_distance_pct:
            return self._reject(proposal, RejectReason.stop_distance_too_large, "stop too wide")

        # --- 6. Requested risk & explicit leverage ------------------------
        risk_pct = (
            proposal.requested_risk_pct
            if proposal.requested_risk_pct is not None
            else cfg.risk_per_trade_pct
        )
        if risk_pct > cfg.max_risk_per_trade_pct:
            return self._reject(
                proposal, RejectReason.risk_too_large, f"requested risk {risk_pct}% too large"
            )
        if proposal.leverage is not None and proposal.leverage > cfg.max_leverage:
            return self._reject(
                proposal, RejectReason.leverage_too_high, f"leverage {proposal.leverage}x too high"
            )

        # --- 7. Risk-at-stop sizing (conservative, capped by leverage) ----
        risk_budget = account.equity * risk_pct / _HUNDRED
        qty = risk_budget / stop_distance
        max_notional = account.equity * cfg.max_leverage
        if qty * entry > max_notional:
            # Cap to max leverage: reduces actual risk below target (never above).
            qty = max_notional / entry

        qty = self._round_qty(qty, symbol_rules)
        min_order_failure = self._min_order_failure(qty, entry, symbol_rules)
        if min_order_failure is not None:
            return self._reject(
                proposal, RejectReason.min_order_size_violates_risk, min_order_failure
            )

        # --- 8. Affordability --------------------------------------------
        notional = qty * entry
        required_margin = notional / cfg.max_leverage
        if required_margin > account.available_balance:
            return self._reject(
                proposal,
                RejectReason.insufficient_balance,
                f"margin {required_margin} > balance {account.available_balance}",
            )

        # --- approved -----------------------------------------------------
        risk_amount = qty * stop_distance
        leverage = notional / account.equity if account.equity > 0 else _ZERO
        return RiskDecision(
            approved=True,
            bot_instance_id=self.bot_instance_id,
            symbol=proposal.symbol,
            side=proposal.side,
            approved_quantity=qty,
            risk_amount=risk_amount,
            stop_distance=stop_distance,
            notional=notional,
            leverage=leverage,
            detail="approved",
        )

    def evaluate_carry(
        self,
        proposal: CarryRiskProposal,
        account: AccountState,
        *,
        market: MarketConditions | None = None,
    ) -> RiskDecision:
        """Risk-approve a delta-neutral carry. Same authority, carry-appropriate sizing.

        Reuses every shared runtime/portfolio gate (emergency stop, mainnet, trading
        disabled, paused, disconnected, stale, symbol/strategy disabled, spread, loss/
        drawdown/exposure caps). It does NOT apply the directional stop/risk-at-stop checks
        (a carry has no stop). Sizing deploys a conservative fraction of equity as perp
        notional, capped by leverage, and requires the tied-up capital to fit balance.
        """
        cfg = self.config
        market = market or MarketConditions()

        common = self._common_gates(proposal.symbol, proposal.strategy_name, account, market)
        if common is not None:
            return self._reject_common(proposal.symbol, proposal.leg_side, *common)

        capital_pct = (
            proposal.requested_capital_pct
            if proposal.requested_capital_pct is not None
            else cfg.carry_capital_pct
        )
        if capital_pct > cfg.max_carry_capital_pct:
            return self._reject_common(
                proposal.symbol,
                proposal.leg_side,
                RejectReason.risk_too_large,
                f"requested carry capital {capital_pct}% > max {cfg.max_carry_capital_pct}%",
            )
        if proposal.leverage is not None and proposal.leverage > cfg.max_leverage:
            return self._reject_common(
                proposal.symbol,
                proposal.leg_side,
                RejectReason.leverage_too_high,
                f"leverage {proposal.leverage}x too high",
            )

        ref = proposal.reference_price
        if ref <= 0:
            return self._reject_common(
                proposal.symbol, proposal.leg_side, RejectReason.unknown_state, "invalid price"
            )

        # Perp notional = capital_pct of equity, capped by max leverage.
        notional = account.equity * capital_pct / _HUNDRED
        max_notional = account.equity * cfg.max_leverage
        if notional > max_notional:
            notional = max_notional

        # Tied-up capital (spot leg + perp margin buffer) must fit available balance.
        required_capital = notional * cfg.carry_capital_multiple
        if required_capital > account.available_balance:
            return self._reject_common(
                proposal.symbol,
                proposal.leg_side,
                RejectReason.insufficient_balance,
                f"carry capital {required_capital} > balance {account.available_balance}",
            )

        qty = (notional / ref).quantize(cfg.qty_precision, rounding=ROUND_DOWN)
        if qty <= 0:
            return self._reject_common(
                proposal.symbol,
                proposal.leg_side,
                RejectReason.min_order_size_violates_risk,
                "sized carry quantity is zero",
            )

        leverage = notional / account.equity if account.equity > 0 else _ZERO
        return RiskDecision(
            approved=True,
            bot_instance_id=self.bot_instance_id,
            symbol=proposal.symbol,
            side=proposal.leg_side,
            approved_quantity=qty,
            notional=qty * ref,
            leverage=leverage,
            detail="approved carry",
        )

    # -------------------------------------------------------------- helpers
    def _common_gates(
        self,
        symbol: str,
        strategy_name: str | None,
        account: AccountState,
        market: MarketConditions,
    ) -> tuple[RejectReason, str] | None:
        """Shared runtime + portfolio gates (gates 1-4). Returns ``(reason, detail)`` or None.

        Used by both :meth:`evaluate` (directional) and :meth:`evaluate_carry`, so the
        deterministic authority over these blocks lives in exactly one place.
        """
        cfg = self.config
        if market.emergency_stop_active:
            return (RejectReason.emergency_stop_active, "emergency stop active")
        if market.is_mainnet and not market.mainnet_trading_allowed:
            return (RejectReason.mainnet_safety_check_failed, "mainnet not permitted")
        if not market.trading_enabled:
            return (RejectReason.trading_disabled, "trading disabled")
        if market.new_entries_paused:
            return (RejectReason.new_entries_paused, "new entries paused")
        if not market.exchange_connected:
            return (RejectReason.exchange_disconnected, "exchange disconnected")
        if market.data_age_seconds > cfg.max_data_age_seconds:
            return (
                RejectReason.stale_data,
                f"data age {market.data_age_seconds}s > {cfg.max_data_age_seconds}s",
            )
        if symbol in cfg.disabled_symbols or (
            cfg.enabled_symbols is not None and symbol not in cfg.enabled_symbols
        ):
            return (RejectReason.symbol_disabled, f"{symbol} disabled")
        if strategy_name and strategy_name in cfg.disabled_strategies:
            return (RejectReason.strategy_disabled, f"{strategy_name} disabled")
        if market.spread_pct > cfg.max_spread_pct:
            return (
                RejectReason.spread_too_high,
                f"spread {market.spread_pct} > {cfg.max_spread_pct}",
            )
        daily_limit = account.ref_day_equity * cfg.max_daily_loss_pct / _HUNDRED
        if -account.realized_pnl_today >= daily_limit and daily_limit > 0:
            return (RejectReason.daily_loss_limit_reached, "daily loss limit")
        weekly_limit = account.ref_week_equity * cfg.max_weekly_loss_pct / _HUNDRED
        if -account.realized_pnl_week >= weekly_limit and weekly_limit > 0:
            return (RejectReason.weekly_loss_limit_reached, "weekly loss limit")
        peak = account.ref_peak_equity
        if peak > 0:
            drawdown_pct = (peak - account.equity) / peak * _HUNDRED
            if drawdown_pct >= cfg.max_total_drawdown_pct:
                return (RejectReason.total_drawdown_limit_reached, f"drawdown {drawdown_pct}%")
        if account.consecutive_losses >= cfg.max_consecutive_losses:
            return (RejectReason.max_consecutive_losses_reached, "max consecutive losses")
        if symbol in account.open_position_symbols:
            return (RejectReason.existing_position_conflict, "position already open")
        if account.open_positions >= cfg.max_open_positions:
            return (RejectReason.too_many_positions, "too many open positions")
        return None

    @staticmethod
    def _stop_on_correct_side(proposal: TradeProposal) -> bool:
        if proposal.side == PositionSide.long:
            return proposal.stop_loss < proposal.entry_price
        return proposal.stop_loss > proposal.entry_price

    def _round_qty(self, qty: Decimal, symbol_rules: SymbolRules | None) -> Decimal:
        if symbol_rules is not None and symbol_rules.qty_step > 0:
            steps = (qty / symbol_rules.qty_step).to_integral_value(rounding=ROUND_DOWN)
            return steps * symbol_rules.qty_step
        return qty.quantize(self.config.qty_precision, rounding=ROUND_DOWN)

    @staticmethod
    def _min_order_failure(
        qty: Decimal, entry: Decimal, symbol_rules: SymbolRules | None
    ) -> str | None:
        if qty <= 0:
            return "sized quantity is zero"
        if symbol_rules is not None:
            if symbol_rules.min_order_qty > 0 and qty < symbol_rules.min_order_qty:
                return f"qty {qty} < min order qty {symbol_rules.min_order_qty}"
            if symbol_rules.min_notional > 0 and qty * entry < symbol_rules.min_notional:
                return f"notional {qty * entry} < min notional {symbol_rules.min_notional}"
        return None

    def _reject(
        self, proposal: TradeProposal, reason: RejectReason, detail: str = ""
    ) -> RiskDecision:
        return self._reject_common(proposal.symbol, proposal.side, reason, detail)

    def _reject_common(
        self, symbol: str, side: PositionSide, reason: RejectReason, detail: str = ""
    ) -> RiskDecision:
        return RiskDecision(
            approved=False,
            bot_instance_id=self.bot_instance_id,
            symbol=symbol,
            side=side,
            reason=reason,
            detail=detail,
        )
