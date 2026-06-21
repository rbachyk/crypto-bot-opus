"""Canonical demo runner (P2P) - the gated, canonical replacement for DemoTradingRunner.

Implements the mandated path: candidate (already produced by the canonical regime -> alpha ->
scoring -> ranked selection engine) -> :class:`PortfolioRiskManager` approval -> demo order via a
:class:`DemoExecutionAdapter`. Strategy/alpha propose, scoring ranks, **risk approves**, execution
executes - this runner never bypasses deterministic risk (CLAUDE.md §24-§25).

Two independent safety latches before any order reaches the demo exchange:

1. **Gates** - :func:`evaluate_demo_gates` must return ``allowed`` (demo enabled, demo creds, own
   CBOT_OPUS prefix, instance isolation, emergency stop inactive, Gate C passed, demo-eligible
   universe, and never mainnet). When not allowed, the runner emits ``demo.runner.locked`` and
   places nothing.
2. **place** - even when gated, ``place`` defaults False (dry-run: the approved order is recorded
   but not sent). A real demo order requires ``place=True`` explicitly.

Demo only. Never mainnet, never real funds.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.execution.demo_execution_adapter import DemoExecutionAdapter
from crypto_trading_bot.execution.demo_gates import DemoGateResult
from crypto_trading_bot.logging_config import get_logger
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskManager
from crypto_trading_bot.research.event_sink import EventSink
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from crypto_trading_bot.safety.ownership import build_client_order_id
from crypto_trading_bot.signals.candidates import CandidateSignal

logger = get_logger(__name__)


@dataclass
class DemoExecutionResult:
    """Outcome of one candidate on the demo path. ``mainnet`` is structurally impossible here."""

    action: str  # "placed" | "dry_run" | "rejected" | "blocked"
    reason: str
    symbol: str | None = None
    side: str | None = None
    client_order_id: str | None = None
    approved_quantity: Decimal | None = None
    order_placed: bool = False
    demo_enabled: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action, "reason": self.reason, "symbol": self.symbol,
            "side": self.side, "client_order_id": self.client_order_id,
            "approved_quantity": (
                str(self.approved_quantity) if self.approved_quantity is not None else None
            ),
            "order_placed": self.order_placed, "demo_enabled": self.demo_enabled,
            "mainnet": False,
        }


@dataclass
class DemoRunResult:
    gates_allowed: bool
    gate_blockers: list[str]
    candidates_seen: int
    approved: int
    placed: int
    rejected: int
    results: list[DemoExecutionResult]

    def to_dict(self) -> dict[str, object]:
        return {
            "gates_allowed": self.gates_allowed, "gate_blockers": self.gate_blockers,
            "candidates_seen": self.candidates_seen, "approved": self.approved,
            "placed": self.placed, "rejected": self.rejected,
            "results": [r.to_dict() for r in self.results], "mainnet": False,
        }


class CanonicalDemoRunner:
    """Approve canonical candidates through portfolio risk and execute them on the demo adapter."""

    def __init__(
        self,
        *,
        adapter: DemoExecutionAdapter,
        manager: PortfolioRiskManager,
        gates: DemoGateResult,
        order_prefix: str = "CBOT_OPUS",
        event_sink: EventSink | None = None,
        place: bool = False,
    ) -> None:
        self.adapter = adapter
        self.manager = manager
        self.gates = gates
        self.order_prefix = order_prefix
        self.events = event_sink
        self.place = place

    def run(
        self,
        candidates: list[CandidateSignal],
        *,
        account: AccountState,
        portfolio: object | None = None,
        market: MarketConditions | None = None,
    ) -> DemoRunResult:
        """Process ranked candidates through risk + demo execution. Places nothing unless gated."""
        if not self.gates.allowed:
            self._emit("locked", blockers=self.gates.blockers)
            logger.warning("demo_runner_locked", blockers=self.gates.blockers)
            return DemoRunResult(
                gates_allowed=False, gate_blockers=self.gates.blockers,
                candidates_seen=len(candidates), approved=0, placed=0, rejected=0,
                results=[
                    DemoExecutionResult("blocked", "demo_gates_failed", symbol=c.symbol)
                    for c in candidates
                ],
            )

        self._emit("started", message=f"{len(candidates)} candidates · place={self.place}")
        results = [
            self._execute(c, account=account, portfolio=portfolio, market=market)
            for c in candidates
        ]
        placed = sum(1 for r in results if r.order_placed)
        approved = sum(1 for r in results if r.action in ("placed", "dry_run"))
        rejected = sum(1 for r in results if r.action == "rejected")
        self._emit("completed", summary={"approved": approved, "placed": placed})
        return DemoRunResult(
            gates_allowed=True, gate_blockers=[], candidates_seen=len(candidates),
            approved=approved, placed=placed, rejected=rejected, results=results,
        )

    def _execute(
        self,
        candidate: CandidateSignal,
        *,
        account: AccountState,
        portfolio: object | None,
        market: MarketConditions | None,
    ) -> DemoExecutionResult:
        if candidate.direction.value not in ("long", "short"):
            return DemoExecutionResult("rejected", "non_entry_direction", symbol=candidate.symbol)
        if candidate.stop_loss is None:
            return DemoExecutionResult("rejected", "missing_stop", symbol=candidate.symbol)
        side = PositionSide(candidate.direction.value)
        proposal = TradeProposal(
            symbol=candidate.symbol, side=side, entry_price=candidate.entry_reference_price,
            stop_loss=candidate.stop_loss, take_profit=candidate.take_profit,
            strategy_name=candidate.strategy_module, timeframe="5m",
        )
        decision = self.manager.evaluate(
            proposal, account=account, trading_mode=TradingMode.bybit_demo,
            market=market, portfolio=portfolio,  # type: ignore[arg-type]
        )
        qty = decision.decision.approved_quantity
        if not decision.approved or qty is None:
            reason = decision.decision.reason.value if decision.decision.reason else "risk_rejected"
            return DemoExecutionResult("rejected", reason, symbol=candidate.symbol, side=side.value)

        coid = build_client_order_id(self.order_prefix, candidate.candidate_id[:12])
        if self.place:
            self.adapter.place_order(
                symbol=candidate.symbol, side=side, qty=qty, client_order_id=coid,
                order_type="Market", stop_loss=candidate.stop_loss,
                take_profit=candidate.take_profit,
            )
            logger.info("demo_order_placed", symbol=candidate.symbol, side=side.value,
                        qty=str(qty), client_order_id=coid)
        return DemoExecutionResult(
            "placed" if self.place else "dry_run",
            "order_placed" if self.place else "approved_dry_run",
            symbol=candidate.symbol, side=side.value, client_order_id=coid,
            approved_quantity=qty, order_placed=self.place,
        )

    def _emit(self, action: str, **extra: object) -> None:
        if self.events is not None:
            self.events.emit(f"demo.runner.{action}", status=action, **extra)
