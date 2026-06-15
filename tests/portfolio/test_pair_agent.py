"""PairAgent: proposals only, symbol-aware, never executes (Phase 17)."""

from __future__ import annotations

import ast
import inspect
from decimal import Decimal

from crypto_trading_bot.domain.enums import PositionSide, TradingMode
from crypto_trading_bot.ml.filter import MLTradeQualityFilter
from crypto_trading_bot.ml.model import BaselineHeuristicModel, ModelMetadata, TradeQualityModel
from crypto_trading_bot.portfolio import agent as agent_module
from crypto_trading_bot.portfolio.agent import AgentProposal, PairAgent
from crypto_trading_bot.portfolio.risk_manager import PortfolioRiskManager
from crypto_trading_bot.portfolio.symbol_config import SymbolConfig, build_symbol_registry
from crypto_trading_bot.risk.models import AccountState, MarketConditions, TradeProposal
from tests.portfolio.helpers import long_continuation_series

D = Decimal


def _eth_agent(**over: object) -> PairAgent:
    reg = build_symbol_registry()
    cfg = reg.get("ETHUSDT")
    return PairAgent(cfg, **over)  # type: ignore[arg-type]


def test_agent_creates_candidate_on_valid_setup() -> None:
    proposal = _eth_agent().propose(long_continuation_series(), trading_mode=TradingMode.backtest)
    assert proposal.has_candidate is True
    assert proposal.strategy_name == "regime_trend_continuation"
    assert proposal.regime == "trend_up"
    assert proposal.candidate is not None
    assert proposal.candidate.symbol == "ETHUSDT"
    assert proposal.candidate.side is PositionSide.long


def test_router_decision_includes_symbol() -> None:
    proposal = _eth_agent().propose(long_continuation_series(), trading_mode=TradingMode.backtest)
    assert proposal.router_decision["symbol"] == "ETHUSDT"
    assert proposal.to_dict()["symbol"] == "ETHUSDT"
    assert proposal.bot_instance_id == "opus"


def test_agent_cannot_execute_directly() -> None:
    agent = _eth_agent()
    for attr in ("execute", "place_order", "submit", "broker", "exchange", "client"):
        assert not hasattr(agent, attr)
    # And the module imports nothing that could place orders.
    tree = ast.parse(inspect.getsource(agent_module))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert [m for m in imported if "exchange" in m or "execution" in m] == []


def test_agent_routes_candidate_to_centralized_portfolio_risk() -> None:
    # The agent produces a candidate; the centralized portfolio risk manager decides.
    reg = build_symbol_registry()
    proposal = _eth_agent().propose(long_continuation_series(), trading_mode=TradingMode.backtest)
    assert proposal.candidate is not None
    decision = PortfolioRiskManager(reg).evaluate(
        proposal.candidate, account=AccountState.fresh(D("100")), trading_mode=TradingMode.backtest
    )
    assert decision.approved is True  # routed and approved by portfolio risk
    # Even an approved candidate is still vetoed by an emergency stop at the portfolio.
    from crypto_trading_bot.portfolio.risk_manager import PortfolioState

    vetoed = PortfolioRiskManager(reg).evaluate(
        proposal.candidate,
        account=AccountState.fresh(D("100")),
        trading_mode=TradingMode.backtest,
        portfolio=PortfolioState(emergency_stop_active=True),
    )
    assert vetoed.approved is False


def test_disabled_symbol_agent_produces_no_candidate() -> None:
    disabled = SymbolConfig(symbol="BTCUSDT", enabled=False)
    proposal = PairAgent(disabled).propose(
        long_continuation_series("BTCUSDT"), trading_mode=TradingMode.backtest
    )
    assert proposal.has_candidate is False
    assert proposal.no_trade_reason == "symbol_disabled"


def test_paper_mode_yields_no_candidate_for_backtest_only_strategies() -> None:
    proposal = _eth_agent().propose(long_continuation_series(), trading_mode=TradingMode.paper)
    assert proposal.has_candidate is False
    assert proposal.no_trade_reason == "no_eligible_strategy"


def test_ml_filter_can_withhold_a_candidate_without_executing() -> None:
    # An ML filter that rejects -> agent withholds the candidate (no execution), and the
    # ML decision carries symbol/strategy/regime context. ML never sizes or executes.
    proposal = _eth_agent(ml_filter=MLTradeQualityFilter(_RejectModel(), threshold=0.5)).propose(
        long_continuation_series(), trading_mode=TradingMode.backtest
    )
    assert proposal.has_candidate is False
    assert proposal.no_trade_reason == "ml_rejected"
    assert proposal.ml_decision is not None
    assert proposal.ml_decision["symbol"] == "ETHUSDT"
    assert proposal.ml_decision["strategy_name"] == "regime_trend_continuation"
    assert proposal.ml_decision["approved"] is False


def test_ml_filter_approval_keeps_candidate() -> None:
    proposal = _eth_agent(
        ml_filter=MLTradeQualityFilter(BaselineHeuristicModel(), threshold=0.0)
    ).propose(long_continuation_series(), trading_mode=TradingMode.backtest)
    assert proposal.has_candidate is True
    assert proposal.ml_decision is not None and proposal.ml_decision["approved"] is True


def test_agent_is_deterministic() -> None:
    series = long_continuation_series()
    a = _eth_agent().propose(series, trading_mode=TradingMode.backtest)
    b = _eth_agent().propose(series, trading_mode=TradingMode.backtest)
    assert a.to_dict() == b.to_dict()
    assert isinstance(a, AgentProposal)


class _RejectModel(TradeQualityModel):
    name = "reject"
    version = "0.0.1"

    def predict_proba(self, features: dict[str, float]) -> float:
        return 0.0

    def metadata(self) -> ModelMetadata:
        return ModelMetadata("reject", "0.0.1", "fs_v1", "lbl_v1", trained=True)


def test_proposal_carries_no_market_state_leak() -> None:
    # A sanity check that proposals are plain data (no exchange/market side effects).
    proposal = _eth_agent().propose(long_continuation_series(), trading_mode=TradingMode.backtest)
    assert isinstance(proposal.to_dict(), dict)
    assert "market" not in proposal.to_dict()
    _ = MarketConditions  # imported for parity with risk tests; unused side effects
    assert isinstance(TradeProposal, type)
