"""Centralized portfolio risk manager (Phase 17) — the final authority for multi-pair.

Pair agents may *propose*; only this manager approves portfolio-level exposure. It wraps
the deterministic per-trade :class:`RiskEngine` (which stays the **sizing** authority) and
adds the portfolio-level gates on top, so it is the **outermost** check: it can veto an
engine-approved trade, and it never approves an engine-rejected one.

Order of checks (most critical first; first failure returned):

1. global: emergency stop, global pause
2. symbol: disabled / kill-switch / paused / mode-not-allowed
3. position counts: per-symbol cap, total cap
4. per-trade sizing via the deterministic risk engine (final sizing authority)
5. portfolio risk caps: per-symbol risk-at-stop, total risk-at-stop, correlated exposure

All decisions are deterministic and explainable (a :class:`RiskDecision` with a
``RejectReason`` and ``bot_instance_id``). Conservative by default: total positions and
total risk are tightly capped so multi-pair can never silently multiply risk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from crypto_trading_bot.domain.enums import PositionSide, RejectReason, TradingMode
from crypto_trading_bot.portfolio.symbol_config import SymbolRegistry
from crypto_trading_bot.risk.engine import RiskEngine
from crypto_trading_bot.risk.models import (
    AccountState,
    MarketConditions,
    RiskDecision,
    TradeProposal,
)

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


def remaining_risk_at_stop(
    side: PositionSide, *, entry: Decimal, stop: Decimal, quantity: Decimal
) -> Decimal:
    """Remaining risk-at-stop ($) for an open position given its *current* stop.

    A position whose stop has been trailed to breakeven or better is **out of risk**: a long
    with ``stop >= entry`` (or a short with ``stop <= entry``) returns ``0``. This is what lets
    a risk-free position stop consuming the portfolio risk budget (and the at-risk position
    cap), so new entries can open while total *at-risk* exposure stays within the limit. It can
    only ever lower a position's risk to zero — never raise it (no escalation).
    """
    if quantity <= 0:
        return _ZERO
    if side == PositionSide.long:
        return quantity * max(_ZERO, entry - stop)
    return quantity * max(_ZERO, stop - entry)


@dataclass(frozen=True)
class PortfolioRiskConfig:
    """Conservative portfolio-level caps (percent of equity / counts)."""

    max_total_risk_pct: Decimal = Decimal("1.5")  # total open risk-at-stop across symbols
    # Cap on **at-risk** open positions. Positions trailed to breakeven+ are out of risk and do
    # NOT count, so more can be opened while total at-risk exposure stays within the caps.
    max_total_positions: int = 1
    # Hard ceiling on ALL open positions (at-risk or risk-free) — an operational/margin cap so
    # risk-free positions cannot stack without bound.
    max_total_open_positions: int = 5
    max_correlated_risk_pct: Decimal = Decimal("1.0")  # same group + same direction cap

    def __post_init__(self) -> None:
        if self.max_total_positions < 1:
            raise ValueError("max_total_positions must be >= 1")
        if self.max_total_open_positions < self.max_total_positions:
            raise ValueError("max_total_open_positions must be >= max_total_positions")
        if self.max_total_risk_pct <= 0:
            raise ValueError("max_total_risk_pct must be positive")


@dataclass(frozen=True)
class OpenPositionRisk:
    """A currently-open position's contribution to portfolio exposure.

    ``risk_amount`` is the position's *remaining* risk-at-stop in dollars — ``0`` once the stop
    is at breakeven or better. Build it from a live stop with :meth:`from_stop` so a trailed /
    scaled-out position correctly reports zero risk.
    """

    symbol: str
    side: PositionSide
    risk_amount: Decimal  # remaining risk-at-stop ($); 0 == out of risk (BE+)
    correlation_group: str = "crypto_major"

    @property
    def is_at_risk(self) -> bool:
        return self.risk_amount > _ZERO

    @classmethod
    def from_stop(
        cls,
        symbol: str,
        side: PositionSide,
        *,
        entry: Decimal,
        stop: Decimal,
        quantity: Decimal,
        correlation_group: str = "crypto_major",
    ) -> OpenPositionRisk:
        """Build from the position's current stop; BE+ → ``risk_amount == 0``."""
        return cls(
            symbol=symbol,
            side=side,
            risk_amount=remaining_risk_at_stop(side, entry=entry, stop=stop, quantity=quantity),
            correlation_group=correlation_group,
        )


@dataclass(frozen=True)
class PortfolioState:
    """Mutable-by-replacement snapshot of portfolio controls + open exposure."""

    emergency_stop_active: bool = False
    global_paused: bool = False
    open_positions: tuple[OpenPositionRisk, ...] = ()

    def positions_for(self, symbol: str) -> int:
        return sum(1 for p in self.open_positions if p.symbol == symbol)

    def at_risk_count(self) -> int:
        """Number of open positions that still carry risk (BE+ positions excluded)."""
        return sum(1 for p in self.open_positions if p.is_at_risk)

    def total_risk(self) -> Decimal:
        return sum((p.risk_amount for p in self.open_positions), _ZERO)

    def symbol_risk(self, symbol: str) -> Decimal:
        return sum((p.risk_amount for p in self.open_positions if p.symbol == symbol), _ZERO)

    def group_directional_risk(self, group: str, side: PositionSide) -> Decimal:
        return sum(
            (
                p.risk_amount
                for p in self.open_positions
                if p.correlation_group == group and p.side == side
            ),
            _ZERO,
        )

    def open_symbols(self) -> frozenset[str]:
        return frozenset(p.symbol for p in self.open_positions)


@dataclass(frozen=True)
class PortfolioDecision:
    """Wraps the risk verdict plus portfolio context (for logging / dashboards)."""

    decision: RiskDecision
    symbol: str
    trading_mode: str
    total_open_positions: int
    total_open_risk: Decimal
    bot_instance_id: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def approved(self) -> bool:
        return self.decision.approved

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "trading_mode": self.trading_mode,
            "total_open_positions": self.total_open_positions,
            "total_open_risk": str(self.total_open_risk),
            "bot_instance_id": self.bot_instance_id,
            "decision": self.decision.to_dict(),
            **self.extra,
        }


class PortfolioRiskManager:
    def __init__(
        self,
        symbols: SymbolRegistry,
        *,
        engine: RiskEngine | None = None,
        config: PortfolioRiskConfig | None = None,
        bot_instance_id: str = "opus",
    ) -> None:
        self.symbols = symbols
        self.engine = engine or RiskEngine(bot_instance_id=bot_instance_id)
        self.config = config or PortfolioRiskConfig()
        self.bot_instance_id = bot_instance_id

    def evaluate(
        self,
        proposal: TradeProposal,
        *,
        account: AccountState,
        trading_mode: TradingMode,
        market: MarketConditions | None = None,
        portfolio: PortfolioState | None = None,
    ) -> PortfolioDecision:
        market = market or MarketConditions()
        portfolio = portfolio or PortfolioState()
        cfg = self.config
        symbol = proposal.symbol

        def wrap(decision: RiskDecision, **extra: Any) -> PortfolioDecision:
            return PortfolioDecision(
                decision=decision,
                symbol=symbol,
                trading_mode=trading_mode.value,
                total_open_positions=len(portfolio.open_positions),
                total_open_risk=portfolio.total_risk(),
                bot_instance_id=self.bot_instance_id,
                extra=extra,
            )

        # --- 1. Global gates ---------------------------------------------
        if portfolio.emergency_stop_active or market.emergency_stop_active:
            return wrap(
                self._reject(proposal, RejectReason.emergency_stop_active, "emergency stop")
            )
        if portfolio.global_paused:
            return wrap(self._reject(proposal, RejectReason.global_pause, "global pause"))

        # --- 2. Symbol gates ---------------------------------------------
        sc = self.symbols.get(symbol)
        if sc is None or not sc.enabled:
            return wrap(self._reject(proposal, RejectReason.symbol_disabled, f"{symbol} disabled"))
        if sc.kill_switch:
            return wrap(
                self._reject(proposal, RejectReason.symbol_kill_switch, f"{symbol} kill switch")
            )
        if sc.paused:
            return wrap(self._reject(proposal, RejectReason.symbol_paused, f"{symbol} paused"))
        if not sc.allows_mode(trading_mode):
            return wrap(
                self._reject(
                    proposal,
                    RejectReason.symbol_mode_not_allowed,
                    f"{symbol} not allowed in {trading_mode.value}",
                )
            )
        if proposal.strategy_name and not sc.allows_strategy(proposal.strategy_name):
            return wrap(
                self._reject(
                    proposal,
                    RejectReason.strategy_disabled,
                    f"{proposal.strategy_name} not allowed",
                )
            )

        # --- 3. Position-count gates -------------------------------------
        if portfolio.positions_for(symbol) >= sc.max_open_positions:
            return wrap(
                self._reject(proposal, RejectReason.max_symbol_positions, "symbol position cap")
            )
        # At-risk cap: breakeven+ positions are out of risk and do not consume a slot.
        if portfolio.at_risk_count() >= cfg.max_total_positions:
            return wrap(
                self._reject(
                    proposal, RejectReason.too_many_positions, "portfolio at-risk position cap"
                )
            )
        # Operational ceiling on ALL open positions (risk-free included).
        if len(portfolio.open_positions) >= cfg.max_total_open_positions:
            return wrap(
                self._reject(
                    proposal, RejectReason.too_many_positions, "portfolio total position cap"
                )
            )

        # --- 4. Deterministic per-trade sizing (final sizing authority) ---
        decision = self.engine.evaluate(
            proposal, account, market=market, symbol_rules=sc.symbol_rules()
        )
        if not decision.approved:
            return wrap(decision)  # the deterministic engine rejected; portfolio never overrides
        risk = decision.risk_amount or _ZERO

        # --- 5. Portfolio risk caps (using the sized risk-at-stop) --------
        symbol_cap = account.equity * sc.max_symbol_risk_pct / _HUNDRED
        if portfolio.symbol_risk(symbol) + risk > symbol_cap:
            return wrap(
                self._reject(proposal, RejectReason.symbol_risk_exceeded, "symbol risk cap")
            )
        total_cap = account.equity * cfg.max_total_risk_pct / _HUNDRED
        if portfolio.total_risk() + risk > total_cap:
            return wrap(
                self._reject(proposal, RejectReason.portfolio_risk_exceeded, "portfolio risk cap")
            )
        group_cap = account.equity * cfg.max_correlated_risk_pct / _HUNDRED
        group_risk = portfolio.group_directional_risk(sc.correlation_group, proposal.side)
        if group_risk + risk > group_cap:
            return wrap(
                self._reject(
                    proposal,
                    RejectReason.correlated_exposure_exceeded,
                    f"correlated ({sc.correlation_group}) exposure cap",
                )
            )

        return wrap(decision, correlation_group=sc.correlation_group)

    # -------------------------------------------------------------- helper
    def _reject(
        self, proposal: TradeProposal, reason: RejectReason, detail: str = ""
    ) -> RiskDecision:
        return RiskDecision(
            approved=False,
            bot_instance_id=self.bot_instance_id,
            symbol=proposal.symbol,
            side=proposal.side,
            reason=reason,
            detail=detail,
        )
