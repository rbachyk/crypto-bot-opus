"""Read/aggregate service backing the dashboard routes.

Reads persisted operational records (scoped to this instance's ``bot_instance_id``)
and assembles the status/analytics payloads. Decimal columns are stored as text on
SQLite, so monetary aggregates are summed in Python (Decimal-exact) rather than via
SQL ``SUM``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from crypto_trading_bot.config.settings import Settings
from crypto_trading_bot.data.repository import kline_to_domain
from crypto_trading_bot.db.models import (
    AccountSnapshot,
    AuditEvent,
    ClosedTrade,
    Fill,
    MarketKline,
    Order,
    Position,
    StrategyDecision,
    StrategySignal,
)
from crypto_trading_bot.db.repositories import (
    AuditEventRepository,
    BotControlStateRepository,
    CarryReportRepository,
    CarryRunRepository,
    GateAReportRepository,
    StrategyExperimentRepository,
    TradingSessionRepository,
)
from crypto_trading_bot.features.regime import RegimeDetector
from crypto_trading_bot.ml.registry import default_model_registry
from crypto_trading_bot.portfolio.symbol_config import build_symbol_registry_from_settings
from crypto_trading_bot.serialization import decimal_str
from crypto_trading_bot.strategies.baseline import MovingAverageTrendPullback
from crypto_trading_bot.strategies.registry import build_default_registry
from crypto_trading_bot.strategies.router import StrategyRouter

_ZERO = Decimal("0")


def serialize_row(obj: Any) -> dict[str, Any]:
    """Generic ORM→dict serializer (Decimal→string, datetime→ISO-8601)."""
    out: dict[str, Any] = {}
    for attr in sa_inspect(obj).mapper.column_attrs:
        value = getattr(obj, attr.key)
        if isinstance(value, Decimal):
            out[attr.key] = decimal_str(value)
        elif isinstance(value, datetime):
            out[attr.key] = value.isoformat()
        else:
            out[attr.key] = value
    return out


class DashboardService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.instance = settings.bot_instance_id
        self.control = BotControlStateRepository(session)
        self.audit = AuditEventRepository(session)
        self.regime_detector = RegimeDetector()
        # Phase 14: registry + router for read-only strategy/selection visibility.
        self.registry = build_default_registry()
        self.router = StrategyRouter(self.registry, bot_instance_id=self.instance)
        # Phase 16: ML model registry for read-only model visibility (no training here).
        self.model_registry = default_model_registry()
        # Phase 17: per-symbol config registry for read-only multi-pair visibility.
        self.symbol_registry = build_symbol_registry_from_settings(settings)
        # Gate A: read-only access to stored backtest→paper validation evidence.
        self.gate_a = GateAReportRepository(session)
        # Carry research: read-only access to stored funding/basis carry evidence.
        self.carry = CarryReportRepository(session)
        # Carry runs: dashboard-triggered paper carry backtests (status + performance).
        self.carry_runs = CarryRunRepository(session)
        # Strategy experiments: dashboard-triggered multi-symbol combined backtests (compare).
        self.experiments = StrategyExperimentRepository(session)
        # Trading sessions: the unit of analytics isolation (a paper/shadow/demo/live run).
        self.sessions = TradingSessionRepository(session)
        # Active analytics scope (set per-request from ?session_id= / ?mode=): None = everything.
        self._scope_session_id: str | None = None
        self._scope_mode: str | None = None

    def set_scope(self, *, session_id: str | None = None, mode: str | None = None) -> None:
        """Restrict every analytics/list query to one run (session) or one trading mode."""
        self._scope_session_id = session_id or None
        self._scope_mode = mode or None

    # ------------------------------------------------------------- generic
    def _apply_scope(self, stmt: Any, model: Any) -> Any:
        """Add the active session/mode filters to a query, when the model carries those columns."""
        if self._scope_session_id and hasattr(model, "session_id"):
            if self._scope_session_id == "__none__":  # the "unassigned" bucket (no session)
                stmt = stmt.where(model.session_id.is_(None))
            else:
                stmt = stmt.where(model.session_id == self._scope_session_id)
        if self._scope_mode and hasattr(model, "trading_mode"):
            stmt = stmt.where(model.trading_mode == self._scope_mode)
        return stmt

    def _scoped(self, model: Any, order_col: Any, *, newest_first: bool = True) -> Any:
        stmt: Any = select(model).where(model.bot_instance_id == self.instance)
        stmt = self._apply_scope(stmt, model)
        return stmt.order_by(order_col.desc() if newest_first else order_col.asc())

    def _sum_decimal(self, values: Sequence[Decimal]) -> Decimal:
        return sum(values, _ZERO)

    # ------------------------------------------------------------ sessions
    def list_sessions(self) -> dict[str, Any]:
        """Trading runs (newest first) with a quick per-run summary — the run picker source.

        Each run is isolated: its trades never mix with another run's, or with backtests, or
        across modes. The summary (trades / net / win-rate) is computed from that run's trades.
        """
        rows = self.sessions.recent(bot_instance_id=self.instance, limit=200)
        # One pass over closed trades, bucketed by session_id (unscoped — we want every run).
        all_trades = self.session.scalars(
            select(ClosedTrade).where(ClosedTrade.bot_instance_id == self.instance)
        ).all()
        by_sid: dict[str, list[ClosedTrade]] = {}
        for t in all_trades:
            if t.session_id:
                by_sid.setdefault(t.session_id, []).append(t)

        def _summary(trades: list[ClosedTrade]) -> dict[str, Any]:
            n = len(trades)
            net = self._sum_decimal([t.net_pnl for t in trades])
            wins = sum(1 for t in trades if t.net_pnl > _ZERO)
            return {
                "trade_count": n,
                "net_profit": decimal_str(net),
                "win_rate": decimal_str(Decimal(wins) / Decimal(n)) if n else None,
            }

        out: list[dict[str, Any]] = []
        for s in rows:
            row = serialize_row(s)
            row.update(_summary(by_sid.get(s.session_id, [])))
            out.append(row)
        # Trades from before sessions existed (or untagged) surface as a synthetic "unassigned".
        untagged = [t for t in all_trades if not t.session_id]
        return {
            "sessions": out,
            "modes": sorted({s.trading_mode for s in rows}),
            "untagged": _summary(untagged) if untagged else None,
        }

    # --------------------------------------------------------------- lists
    def list_orders(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.session.scalars(self._scoped(Order, Order.created_at).limit(limit)).all()
        return [serialize_row(r) for r in rows]

    def list_fills(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.session.scalars(self._scoped(Fill, Fill.created_at).limit(limit)).all()
        return [serialize_row(r) for r in rows]

    def list_positions(self, *, open_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        stmt = self._scoped(Position, Position.created_at)
        if open_only:
            stmt = stmt.where(Position.is_open.is_(True))
        return [serialize_row(r) for r in self.session.scalars(stmt.limit(limit)).all()]

    def list_signals(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.session.scalars(
            self._scoped(StrategySignal, StrategySignal.created_at).limit(limit)
        ).all()
        return [serialize_row(r) for r in rows]

    def list_decisions(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.session.scalars(
            self._scoped(StrategyDecision, StrategyDecision.created_at).limit(limit)
        ).all()
        return [serialize_row(r) for r in rows]

    def list_audit(
        self, *, event_type: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        stmt = self._scoped(AuditEvent, AuditEvent.created_at)
        if event_type:
            stmt = stmt.where(AuditEvent.event_type == event_type)
        return [serialize_row(r) for r in self.session.scalars(stmt.limit(limit)).all()]

    def list_trades(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        symbol: str | None = None,
        side: str | None = None,
        strategy: str | None = None,
        mode: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        stmt = self._scoped(ClosedTrade, ClosedTrade.closed_at)
        if start is not None:
            stmt = stmt.where(ClosedTrade.closed_at >= start)
        if end is not None:
            stmt = stmt.where(ClosedTrade.closed_at <= end)
        if symbol:
            stmt = stmt.where(ClosedTrade.symbol == symbol)
        if side:
            stmt = stmt.where(ClosedTrade.side == side)
        if strategy:
            stmt = stmt.where(ClosedTrade.strategy_name == strategy)
        if mode:
            stmt = stmt.where(ClosedTrade.trading_mode == mode)
        rows = self.session.scalars(stmt.offset(offset).limit(limit)).all()
        return [serialize_row(r) for r in rows]

    def _closed_trades(self) -> list[ClosedTrade]:
        stmt = select(ClosedTrade).where(ClosedTrade.bot_instance_id == self.instance)
        stmt = self._apply_scope(stmt, ClosedTrade).order_by(ClosedTrade.closed_at.asc())
        return list(self.session.scalars(stmt).all())

    def filtered_trades(
        self,
        *,
        symbol: str | None = None,
        strategy: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[ClosedTrade]:
        """Scope-aware closed trades, further narrowed by the chart filter bar (chronological)."""
        stmt = select(ClosedTrade).where(ClosedTrade.bot_instance_id == self.instance)
        stmt = self._apply_scope(stmt, ClosedTrade)
        if symbol:
            stmt = stmt.where(ClosedTrade.symbol == symbol)
        if strategy:
            stmt = stmt.where(ClosedTrade.strategy_name == strategy)
        if start is not None:
            stmt = stmt.where(ClosedTrade.closed_at >= start)
        if end is not None:
            stmt = stmt.where(ClosedTrade.closed_at <= end)
        return list(self.session.scalars(stmt.order_by(ClosedTrade.closed_at.asc())).all())

    # -------------------------------------------------------------- status
    def _pnl_since(self, since: datetime) -> Decimal:
        stmt = select(ClosedTrade).where(
            ClosedTrade.bot_instance_id == self.instance, ClosedTrade.closed_at >= since
        )
        stmt = self._apply_scope(stmt, ClosedTrade)
        return self._sum_decimal([t.net_pnl for t in self.session.scalars(stmt).all()])

    def status(self) -> dict[str, Any]:
        control = self.control.get_or_create(bot_instance_id=self.instance)
        emergency = bool(self.settings.emergency_stop_active or control.emergency_stop_active)
        paused = bool(control.new_entries_paused)
        bot_status = "emergency_stop" if emergency else ("paused" if paused else "active")

        open_positions = self.session.scalars(
            select(Position).where(
                Position.bot_instance_id == self.instance, Position.is_open.is_(True)
            )
        ).all()

        latest_snapshot = self.session.scalars(
            self._scoped(AccountSnapshot, AccountSnapshot.created_at).limit(1)
        ).first()
        starting = Decimal(str(self.settings.account_starting_capital_usd))
        all_trades = self._closed_trades()
        realized = self._sum_decimal([t.net_pnl for t in all_trades])
        current_equity = latest_snapshot.equity if latest_snapshot else starting + realized
        unrealized = self._sum_decimal([p.unrealized_pnl for p in open_positions])

        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=now.weekday())

        last_decision = self.session.scalars(
            self._scoped(StrategyDecision, StrategyDecision.created_at).limit(1)
        ).first()
        last_kline = self.session.scalars(
            self._scoped(MarketKline, MarketKline.open_time).limit(1)
        ).first()
        baseline = MovingAverageTrendPullback()
        active_strategy = last_decision.strategy_name if last_decision else baseline.name
        regime = self.current_regime()

        return {
            "bot_status": bot_status,
            "bot_instance_id": self.instance,
            "environment": self.settings.environment.value,
            "trading_mode": self.settings.trading_mode.value,
            "exchange": self.settings.exchange,
            "active_symbols": list(self.settings.symbols),
            "current_positions": [serialize_row(p) for p in open_positions],
            "open_position_count": len(open_positions),
            "current_equity": decimal_str(current_equity),
            "realized_pnl": decimal_str(realized),
            "unrealized_pnl": decimal_str(unrealized),
            "daily_pnl": decimal_str(self._pnl_since(day_start)),
            "weekly_pnl": decimal_str(self._pnl_since(week_start)),
            "open_risk": decimal_str(_ZERO),  # per-position stop risk: tracked from Phase 8
            "active_strategy": active_strategy,
            "strategy_version": baseline.version,
            "current_regime": regime.get("regime") if regime else None,
            "regime_snapshot": regime,  # full classification (reasons + features)
            "last_decision": serialize_row(last_decision) if last_decision else None,
            "last_data_timestamp": last_kline.open_time.isoformat() if last_kline else None,
            "risk_state": {
                "emergency_stop_active": emergency,
                "new_entries_paused": paused,
                "max_daily_loss_pct": str(self.settings.max_daily_loss_pct),
                "max_total_drawdown_pct": str(self.settings.max_total_drawdown_pct),
            },
            "emergency_stop_active": emergency,
        }

    # -------------------------------------------------------------- regime
    def current_regime(self) -> dict[str, Any] | None:
        """Classify the live regime from the most recent stored klines.

        Read-only and non-look-ahead: uses only persisted closed candles for the
        most recently ingested (symbol, timeframe). Returns ``None`` when no market
        data has been ingested; an ``insufficient_data`` no-trade snapshot is
        returned when fewer than ``min_bars`` candles are available.
        """
        latest = self.session.scalars(
            self._scoped(MarketKline, MarketKline.open_time).limit(1)
        ).first()
        if latest is None:
            return None
        # Pull a generous, bounded window of the newest candles for that series.
        window = self.regime_detector.config.min_bars + 5
        stmt = (
            select(MarketKline)
            .where(
                MarketKline.bot_instance_id == self.instance,
                MarketKline.exchange == latest.exchange,
                MarketKline.symbol == latest.symbol,
                MarketKline.timeframe == latest.timeframe,
            )
            .order_by(MarketKline.open_time.desc())
            .limit(window)
        )
        rows = list(self.session.scalars(stmt).all())
        rows.reverse()  # oldest -> newest for the detector
        history = [kline_to_domain(r) for r in rows]
        snapshot = self.regime_detector.classify(
            history, symbol=latest.symbol, timeframe=latest.timeframe
        )
        return snapshot.to_dict()

    def performance_by_regime(self, *, starting_equity: Decimal) -> dict[str, Any]:
        """Closed-trade performance grouped by the regime recorded at entry."""
        return self._grouped(lambda t: t.regime or "unknown", starting_equity=starting_equity)

    def _grouped(self, key: Any, *, starting_equity: Decimal) -> dict[str, Any]:
        from crypto_trading_bot.dashboard import performance

        groups: dict[str, list[ClosedTrade]] = {}
        for trade in self._closed_trades():
            groups.setdefault(str(key(trade)), []).append(trade)
        return {
            k: performance.summarize(trades, starting_equity=starting_equity)
            for k, trades in sorted(groups.items())
        }

    def performance_breakdowns(self, *, starting_equity: Decimal) -> dict[str, Any]:
        """Closed-trade performance grouped by side / strategy / regime / mode / session.

        The TradeZella-style analytics view: the same metrics sliced every way CLAUDE.md asks
        for (by symbol/side/strategy/regime/mode/time-of-day), each via ``performance.summarize``.
        """
        return {
            "by_side": self._grouped(lambda t: t.side, starting_equity=starting_equity),
            "by_strategy": self._grouped(
                lambda t: t.strategy_name or "unknown", starting_equity=starting_equity
            ),
            "by_regime": self._grouped(
                lambda t: t.regime or "unknown", starting_equity=starting_equity
            ),
            "by_mode": self._grouped(lambda t: t.trading_mode, starting_equity=starting_equity),
            "by_session": self._grouped(
                lambda t: f"{t.closed_at.hour:02d}h" if t.closed_at else "unknown",
                starting_equity=starting_equity,
            ),
        }

    def daily_pnl(self) -> list[dict[str, Any]]:
        """Per-day realized net P&L + trade count (for a calendar heatmap)."""
        days: dict[str, dict[str, Any]] = {}
        for trade in self._closed_trades():
            day = trade.closed_at.date().isoformat() if trade.closed_at else "unknown"
            bucket = days.setdefault(day, {"date": day, "net_pnl": _ZERO, "trades": 0})
            bucket["net_pnl"] += trade.net_pnl
            bucket["trades"] += 1
        return [
            {"date": d["date"], "net_pnl": decimal_str(d["net_pnl"]), "trades": d["trades"]}
            for d in sorted(days.values(), key=lambda x: x["date"])
        ]

    # -------------------------------------------------------- strategies
    def list_strategies(self) -> list[dict[str, Any]]:
        """Inspectable registry metadata (version/config/validation/enabled/regimes)."""
        return [entry.metadata() for entry in self.registry.all()]

    def list_models(self) -> list[dict[str, Any]]:
        """Read-only ML model registry metadata (status/version/allowed modes/metrics)."""
        return [entry.metadata() for entry in self.model_registry.all()]

    def router_decision(self) -> dict[str, Any]:
        """The current router decision for this instance's symbol + trading mode.

        Read-only: classifies the live regime from the latest stored klines, then runs
        the deterministic router. It selects only — it never places orders, and the
        deterministic risk engine remains the final authority on any selected proposal.
        """
        regime = self.current_regime()
        regime_value = regime.get("regime") if regime else None
        decision = self.router.select(
            regime=regime_value,
            symbol=self.settings.default_symbol,
            trading_mode=self.settings.trading_mode,
        )
        return decision.to_dict()

    # ----------------------------------------------------- multi-pair (P17)
    def list_symbols(self) -> list[dict[str, Any]]:
        """Per-symbol config + live status (open positions, realized P&L per symbol)."""
        out: list[dict[str, Any]] = []
        for cfg in self.symbol_registry.all():
            open_positions = self.session.scalars(
                select(Position).where(
                    Position.bot_instance_id == self.instance,
                    Position.symbol == cfg.symbol,
                    Position.is_open.is_(True),
                )
            ).all()
            realized = self._sum_decimal(
                [t.net_pnl for t in self._closed_trades() if t.symbol == cfg.symbol]
            )
            meta = cfg.metadata()
            meta["open_position_count"] = len(open_positions)
            meta["realized_pnl"] = decimal_str(realized)
            out.append(meta)
        return out

    def portfolio_state(self) -> dict[str, Any]:
        """Read-only portfolio-level snapshot (counts + enabled symbols + caps)."""
        open_positions = self.session.scalars(
            select(Position).where(
                Position.bot_instance_id == self.instance, Position.is_open.is_(True)
            )
        ).all()
        control = self.control.get_or_create(bot_instance_id=self.instance)
        emergency = bool(self.settings.emergency_stop_active or control.emergency_stop_active)
        return {
            "bot_instance_id": self.instance,
            "trading_mode": self.settings.trading_mode.value,
            "enabled_symbols": self.symbol_registry.enabled_symbols(),
            "total_open_positions": len(open_positions),
            "open_position_symbols": sorted({p.symbol for p in open_positions}),
            "emergency_stop_active": emergency,
            "new_entries_paused": bool(control.new_entries_paused),
            # Portfolio risk-at-stop tracking is computed at decision time by the
            # PortfolioRiskManager; persisting live open-risk is planned.
            "total_open_risk": decimal_str(_ZERO),
        }

    def performance_by_symbol(self, *, starting_equity: Decimal) -> dict[str, Any]:
        """Closed-trade performance grouped by symbol."""
        from crypto_trading_bot.dashboard import performance

        groups: dict[str, list[ClosedTrade]] = {}
        for trade in self._closed_trades():
            groups.setdefault(trade.symbol, []).append(trade)
        return {
            symbol: performance.summarize(trades, starting_equity=starting_equity)
            for symbol, trades in sorted(groups.items())
        }

    # ------------------------------------------------------- Gate A results
    def gate_a_latest(self) -> dict[str, Any]:
        """The latest stored Gate A run (per-strategy results + overall).

        Read-only research **evidence** — a `passed` strategy is NOT thereby enabled for
        paper/demo/live; promotion remains a manual `validation_status` change.
        """
        run_id = self.gate_a.latest_run_id(bot_instance_id=self.instance)
        if run_id is None:
            return {"run_id": None, "strategies": [], "overall": {"passed": 0, "total": 0}}
        rows = self.gate_a.for_run(run_id, bot_instance_id=self.instance)
        first = rows[0] if rows else None
        strategies = [self._gate_a_row(r) for r in rows]
        return {
            "run_id": run_id,
            "created_at": first.created_at.isoformat() if first else None,
            "symbol": first.symbol if first else None,
            "timeframe": first.timeframe if first else None,
            "window": (
                [
                    first.window_start.isoformat() if first and first.window_start else None,
                    first.window_end.isoformat() if first and first.window_end else None,
                ]
                if first
                else [None, None]
            ),
            "overall": {"passed": sum(1 for r in rows if r.passed), "total": len(rows)},
            "strategies": strategies,
            "note": "research evidence only — a pass does NOT enable demo/live",
        }

    @staticmethod
    def _gate_a_row(r: Any) -> dict[str, Any]:
        report = r.report or {}
        return {
            "strategy_name": r.strategy_name,
            "strategy_version": r.strategy_version,
            "config_version": r.config_version,
            "passed": r.passed,
            "trade_count": r.trade_count,
            "net_profit": decimal_str(r.net_profit),
            "expectancy_r": decimal_str(r.expectancy_r),
            "profit_factor": decimal_str(r.profit_factor),
            "max_drawdown_pct": decimal_str(r.max_drawdown_pct),
            "oos_trade_count": r.oos_trade_count,
            "oos_net_profit": decimal_str(r.oos_net_profit),
            "oos_expectancy_r": decimal_str(r.oos_expectancy_r),
            "oos_profit_factor": decimal_str(r.oos_profit_factor),
            "oos_max_drawdown_pct": decimal_str(r.oos_max_drawdown_pct),
            "gate_a": report.get("gate_a"),
            "breakdowns": report.get("breakdowns"),
        }

    def carry_latest(self) -> dict[str, Any]:
        """The latest stored funding- and basis-carry research results.

        Read-only research **evidence** for the funding/basis carry direction — a positive
        edge is NOT an authorization to trade; promotion stays a gate-controlled change.
        """
        funding = self.carry.latest(bot_instance_id=self.instance, report_type="funding")
        basis = self.carry.latest(bot_instance_id=self.instance, report_type="basis")
        return {
            "funding": self._carry_row(funding),
            "basis": self._carry_row(basis),
            "note": "research evidence only — a positive carry edge does NOT enable demo/live",
        }

    @staticmethod
    def _carry_row(r: Any) -> dict[str, Any] | None:
        if r is None:
            return None
        return {
            "run_id": r.run_id,
            "report_type": r.report_type,
            "symbol": r.symbol,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "window": [
                r.window_start.isoformat() if r.window_start else None,
                r.window_end.isoformat() if r.window_end else None,
            ],
            "n_settlements": r.n_settlements,
            "interval_hours": r.interval_hours,
            "years": decimal_str(r.years),
            "net_annualized": decimal_str(r.net_annualized),
            "net_annualized_stress": decimal_str(r.net_annualized_stress),
            "edge_positive": r.edge_positive,
            "edge_positive_stress": r.edge_positive_stress,
            "report": r.report,
        }

    def list_carry_runs(self, *, limit: int = 25) -> list[dict[str, Any]]:
        """Dashboard-triggered paper carry runs (status + performance). Read-only."""
        rows = self.carry_runs.recent(bot_instance_id=self.instance, limit=limit)
        return [self._carry_run_row(r) for r in rows]

    @staticmethod
    def _carry_run_row(r: Any) -> dict[str, Any]:
        return {
            "run_id": r.run_id,
            "status": r.status,
            "mode": r.mode,
            "symbol": r.symbol,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "window": [
                r.window_start.isoformat() if r.window_start else None,
                r.window_end.isoformat() if r.window_end else None,
            ],
            "events": r.events,
            "opened": r.opened,
            "unwound": r.unwound,
            "funding_collected": decimal_str(r.funding_collected),
            "fees_paid": decimal_str(r.fees_paid),
            "realized_net_pnl": decimal_str(r.realized_net_pnl),
            "starting_equity": decimal_str(r.starting_equity),
            "ending_equity": decimal_str(r.ending_equity),
            "error": r.error,
        }

    def viable_variants(self, *, per_family: int = 2) -> dict[str, list[str]]:
        """Top-``per_family`` variants per family from the latest individual screen runs.

        Reads the most recent completed *variant screen* experiment per variant and keeps the
        best by out-of-sample net — the anti-exponential filter that bounds the suite product.
        Returns ``{}`` if nothing has been screened yet.
        """
        from crypto_trading_bot.strategies.suites import (
            VariantScreenResult,
            select_viable_variants,
        )
        from crypto_trading_bot.strategies.suites import variant as get_variant

        rows = self.experiments.recent(bot_instance_id=self.instance, limit=500)
        seen: set[str] = set()
        results: list[VariantScreenResult] = []
        for r in rows:  # newest-first → first occurrence per variant is the latest screen
            if r.status != "completed" or not r.variant or r.variant in seen:
                continue
            seen.add(r.variant)
            try:
                family = get_variant(r.variant).family
            except KeyError:
                continue  # variant removed from the catalog since the screen
            results.append(
                VariantScreenResult(
                    variant=r.variant,
                    family=family,
                    oos_net_profit=r.oos_net_profit or _ZERO,
                    oos_passed=bool(r.oos_passed),
                    trade_count=r.oos_trade_count or 0,
                )
            )
        return select_viable_variants(results, per_family=per_family) if results else {}

    def list_experiments(self, *, limit: int = 100) -> dict[str, Any]:
        """Strategy experiments (multi-symbol combined backtests) for side-by-side comparison."""
        rows = [
            self._experiment_row(r)
            for r in self.experiments.recent(bot_instance_id=self.instance, limit=limit)
        ]
        return {
            "experiments": rows,
            "paused": self.control.experiments_paused(bot_instance_id=self.instance),
            "note": "research/comparison only — a good result does NOT enable demo/live",
        }

    @staticmethod
    def _experiment_row(r: Any) -> dict[str, Any]:
        return {
            "run_id": r.run_id,
            "status": r.status,
            "progress": r.progress,
            "strategy_name": r.strategy_name,
            "family": r.family,
            "variant": r.variant,
            "config_version": r.config_version,
            "config": r.config,
            "symbols": r.symbols,
            "timeframe": r.timeframe,
            "starting_equity": decimal_str(r.starting_equity),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "window": [
                r.window_start.isoformat() if r.window_start else None,
                r.window_end.isoformat() if r.window_end else None,
            ],
            "trade_count": r.trade_count,
            "net_profit": decimal_str(r.net_profit),
            "profit_factor": decimal_str(r.profit_factor),
            "expectancy_r": decimal_str(r.expectancy_r),
            "win_rate": decimal_str(r.win_rate),
            "max_drawdown_pct": decimal_str(r.max_drawdown_pct),
            "oos_passed": r.oos_passed,
            "oos_trade_count": r.oos_trade_count,
            "oos_net_profit": decimal_str(r.oos_net_profit),
            "oos_expectancy_r": decimal_str(r.oos_expectancy_r),
            "oos_profit_factor": decimal_str(r.oos_profit_factor),
            "oos_max_drawdown_pct": decimal_str(r.oos_max_drawdown_pct),
            "error": r.error,
        }

    def cancel_pending_experiments(self) -> dict[str, Any]:
        """Cancel every queued **and** running experiment (running aborts mid-backtest)."""
        cancelled = self.experiments.cancel_active(bot_instance_id=self.instance)
        return {"cancelled": cancelled}

    def clear_all_experiments(self) -> dict[str, Any]:
        """Delete every experiment row and un-pause (a cleared queue is ready to run)."""
        deleted = self.experiments.delete_all(bot_instance_id=self.instance)
        self.control.set_flags(bot_instance_id=self.instance, experiments_paused=False)
        return {"deleted": deleted}

    def set_experiments_paused(self, paused: bool) -> dict[str, Any]:
        """Durably pause/resume the experiment worker (survives restarts) + audit it."""
        self.control.set_flags(bot_instance_id=self.instance, experiments_paused=paused)
        self.audit.record(
            bot_instance_id=self.instance,
            event_type="experiments_pause" if paused else "experiments_resume",
            message=("experiment worker paused" if paused else "experiment worker resumed"),
            severity="info",
            trading_mode=self.settings.trading_mode.value,
            context={"source": "dashboard"},
        )
        return {"paused": paused}

    def control_state(self) -> dict[str, Any]:
        return serialize_row(self.control.get_or_create(bot_instance_id=self.instance))

    # ------------------------------------------------------------ controls
    def _set_control(
        self,
        *,
        event_type: str,
        message: str,
        severity: str = "info",
        new_entries_paused: bool | None = None,
        emergency_stop_active: bool | None = None,
        flatten_requested: bool = False,
    ) -> dict[str, Any]:
        state = self.control.set_flags(
            bot_instance_id=self.instance,
            new_entries_paused=new_entries_paused,
            emergency_stop_active=emergency_stop_active,
            flatten_requested=flatten_requested,
        )
        self.audit.record(
            bot_instance_id=self.instance,
            event_type=event_type,
            message=message,
            severity=severity,
            trading_mode=self.settings.trading_mode.value,
            context={"source": "dashboard"},
        )
        return serialize_row(state)

    def pause(self) -> dict[str, Any]:
        return self._set_control(
            event_type="control_pause", message="new entries paused", new_entries_paused=True
        )

    def resume(self) -> dict[str, Any]:
        return self._set_control(
            event_type="control_resume", message="new entries resumed", new_entries_paused=False
        )

    def emergency_stop(self) -> dict[str, Any]:
        return self._set_control(
            event_type="control_emergency_stop",
            message="emergency stop activated",
            severity="critical",
            emergency_stop_active=True,
            new_entries_paused=True,
        )

    def clear_emergency_stop(self) -> dict[str, Any]:
        return self._set_control(
            event_type="control_clear_emergency_stop",
            message="emergency stop cleared",
            severity="warning",
            emergency_stop_active=False,
        )

    def flatten(self) -> dict[str, Any]:
        open_count = self.session.scalars(
            select(Position).where(
                Position.bot_instance_id == self.instance, Position.is_open.is_(True)
            )
        ).all()
        state = self._set_control(
            event_type="control_flatten",
            message=f"flatten requested ({len(open_count)} open position(s))",
            severity="warning",
            flatten_requested=True,
        )
        # No real/demo execution exists yet (Phase 8); this records the request only.
        state["open_positions"] = len(open_count)
        state["note"] = "flatten request recorded; execution begins in Phase 8 (demo)"
        return state
