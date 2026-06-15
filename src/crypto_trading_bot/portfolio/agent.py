"""PairAgent — one agent per symbol (Phase 17).

A pair agent owns symbol-specific state (its :class:`SymbolConfig`, a per-symbol regime
detector + strategy router, the latest regime/feature snapshot) and turns market data into
a **candidate trade proposal** — and *nothing else*. It:

* **cannot execute** — it has no broker / exchange / portfolio reference and no
  ``execute``/``place_order`` method (test-enforced),
* routes every candidate to the centralized :class:`PortfolioRiskManager` (the caller
  hands ``proposal.candidate`` to portfolio risk; the agent never calls risk itself),
* is **symbol-aware** — its `symbol` flows into the router (eligibility may differ per
  symbol) and into every record,
* may optionally run the Phase 16 ML trade-quality filter on a candidate (approve/reject
  only — ML never sizes, executes, or alters portfolio risk).

Flow: market data → **pair agent** (regime → router → strategy candidate → optional ML)
→ centralized portfolio risk → execution.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from crypto_trading_bot.domain.enums import TradingMode
from crypto_trading_bot.domain.market_data import Kline
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.ml.dataset import features_from_inputs
from crypto_trading_bot.portfolio.symbol_config import SymbolConfig
from crypto_trading_bot.risk.models import TradeProposal
from crypto_trading_bot.strategies.registry import StrategyRegistry, build_default_registry
from crypto_trading_bot.strategies.router import StrategyRouter

if TYPE_CHECKING:
    from crypto_trading_bot.ml.filter import MLTradeQualityFilter


@dataclass(frozen=True)
class AgentProposal:
    """A pair agent's per-bar output: a candidate (or an explicit no-trade) + context."""

    symbol: str
    trading_mode: str
    regime: str | None
    bot_instance_id: str
    router_decision: dict[str, Any]
    candidate: TradeProposal | None = None
    strategy_name: str | None = None
    signal_reason_codes: tuple[str, ...] = ()
    ml_decision: dict[str, Any] | None = None
    no_trade_reason: str | None = None
    features: dict[str, float | None] = field(default_factory=dict)

    @property
    def has_candidate(self) -> bool:
        return self.candidate is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "trading_mode": self.trading_mode,
            "regime": self.regime,
            "bot_instance_id": self.bot_instance_id,
            "strategy_name": self.strategy_name,
            "has_candidate": self.has_candidate,
            "signal_reason_codes": list(self.signal_reason_codes),
            "no_trade_reason": self.no_trade_reason,
            "router_decision": self.router_decision,
            "ml_decision": self.ml_decision,
        }


class PairAgent:
    def __init__(
        self,
        config: SymbolConfig,
        *,
        registry: StrategyRegistry | None = None,
        regime_detector: RegimeDetector | None = None,
        ml_filter: MLTradeQualityFilter | None = None,
        bot_instance_id: str = "opus",
    ) -> None:
        self.config = config
        self.symbol = config.symbol
        self.registry = registry or build_default_registry()
        self.router = StrategyRouter(self.registry, bot_instance_id=bot_instance_id)
        self.regime_detector = regime_detector or RegimeDetector()
        self.ml_filter = ml_filter
        self.bot_instance_id = bot_instance_id
        # Symbol-specific state (latest observation).
        self.latest_regime: str | None = None
        self.latest_features: dict[str, float | None] = {}

    def propose(self, history: Sequence[Kline], *, trading_mode: TradingMode) -> AgentProposal:
        """Produce a candidate proposal (or an explicit no-trade) for this symbol.

        Never executes and never calls portfolio risk — it only *proposes*.
        """
        regime = self.regime_detector.classify(history).regime.value
        self.latest_regime = regime
        # Use the decision bar's time (deterministic + meaningful), not wall-clock.
        decision_time = history[-1].open_time if history else None
        router_decision = self.router.select(
            regime=regime, symbol=self.symbol, trading_mode=trading_mode, timestamp=decision_time
        )
        rd = router_decision.to_dict()

        def no_trade(reason: str) -> AgentProposal:
            return AgentProposal(
                symbol=self.symbol,
                trading_mode=trading_mode.value,
                regime=regime,
                bot_instance_id=self.bot_instance_id,
                router_decision=rd,
                no_trade_reason=reason,
            )

        # A disabled symbol never produces an (executable) candidate at the source; the
        # centralized portfolio risk manager is the second, authoritative gate.
        if not self.config.enabled:
            return no_trade("symbol_disabled")

        chosen = router_decision.chosen_strategy
        if chosen is None:
            return no_trade(router_decision.no_trade_reason or "no_strategy_selected")
        if not self.config.allows_strategy(chosen):
            return no_trade("strategy_not_allowed_for_symbol")

        entry = self.registry.get(chosen)
        if entry is None:  # pragma: no cover - router only chooses registered strategies
            return no_trade("strategy_not_registered")
        signal = entry.strategy.evaluate(history)
        self.latest_features = dict(signal.features)
        if not signal.is_entry or signal.stop_loss is None:
            return AgentProposal(
                symbol=self.symbol,
                trading_mode=trading_mode.value,
                regime=regime,
                bot_instance_id=self.bot_instance_id,
                router_decision=rd,
                strategy_name=chosen,
                signal_reason_codes=signal.reason_codes,
                no_trade_reason="no_entry_signal",
                features=dict(signal.features),
            )

        candidate = TradeProposal.from_signal(
            signal,
            symbol=self.symbol,
            entry_price=history[-1].close,
            strategy_name=chosen,
        )

        # Optional Phase 16 ML trade-quality filter (approve/reject only).
        ml_decision_dict: dict[str, Any] | None = None
        if self.ml_filter is not None:
            planned_rr = float(signal.planned_rr) if signal.planned_rr is not None else 0.0
            feats = features_from_inputs(
                side=signal.type.value,
                planned_rr=planned_rr,
                regime=regime,
                snapshot=signal.features,
            )
            ml = self.ml_filter.evaluate(feats)
            ml_decision_dict = {
                **ml.to_dict(),
                "symbol": self.symbol,
                "strategy_name": chosen,
                "regime": regime,
            }
            if not ml.approved:
                return AgentProposal(
                    symbol=self.symbol,
                    trading_mode=trading_mode.value,
                    regime=regime,
                    bot_instance_id=self.bot_instance_id,
                    router_decision=rd,
                    strategy_name=chosen,
                    signal_reason_codes=signal.reason_codes,
                    ml_decision=ml_decision_dict,
                    no_trade_reason="ml_rejected",
                    features=dict(signal.features),
                )

        return AgentProposal(
            symbol=self.symbol,
            trading_mode=trading_mode.value,
            regime=regime,
            bot_instance_id=self.bot_instance_id,
            router_decision=rd,
            candidate=candidate,
            strategy_name=chosen,
            signal_reason_codes=signal.reason_codes,
            ml_decision=ml_decision_dict,
            features=dict(signal.features),
        )


def planned_risk_amount(proposal: TradeProposal, *, quantity: Decimal) -> Decimal:
    """Risk-at-stop for a sized proposal (helper for portfolio exposure accounting)."""
    return abs(proposal.entry_price - proposal.stop_loss) * quantity
