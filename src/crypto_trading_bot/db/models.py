"""SQLAlchemy ORM models for core operational records (Phase 2).

These are *persistence records*, not execution logic. They describe the shape of
data the bot will write in later phases (orders, fills, positions, trades,
strategy/risk decisions, snapshots, audit). No order is placed and no exchange is
contacted here.

Conventions:

* enum-like fields are stored as their string ``value`` for portability;
* all money/price/quantity/fee/P&L/risk fields use :class:`DecimalType`;
* every model inherits ``id`` / ``bot_instance_id`` / ``created_at`` from
  :class:`RecordBase`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from crypto_trading_bot.db.base import RecordBase
from crypto_trading_bot.db.types import JSON_TYPE, DecimalType, UTCDateTime


class Order(RecordBase):
    __tablename__ = "orders"

    # Trading run this record belongs to (isolates paper run #1 from #2 from demo/live).
    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="new")
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    price: Mapped[Decimal | None] = mapped_column(DecimalType())
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalType())
    quantity: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    filled_quantity: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    strategy_name: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Fill(RecordBase):
    __tablename__ = "fills"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), index=True)
    exec_id: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    price: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    fee: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    fee_currency: Mapped[str | None] = mapped_column(String(16))
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Position(RecordBase):
    __tablename__ = "positions"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    leverage: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("1"))
    liquidation_price: Mapped[Decimal | None] = mapped_column(DecimalType())
    unrealized_pnl: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    realized_pnl: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClosedTrade(RecordBase):
    """A fully closed trade with realized economics (planned vs realized RR)."""

    __tablename__ = "closed_trades"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    strategy_name: Mapped[str | None] = mapped_column(String(64), index=True)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    quantity: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    fees: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    funding: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    net_pnl: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    initial_risk: Mapped[Decimal | None] = mapped_column(DecimalType())
    r_multiple: Mapped[Decimal | None] = mapped_column(DecimalType())
    planned_rr: Mapped[Decimal | None] = mapped_column(DecimalType())
    realized_rr: Mapped[Decimal | None] = mapped_column(DecimalType())
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Market regime at entry (Phase 11); nullable for legacy/no-detector rows.
    regime: Mapped[str | None] = mapped_column(String(32), index=True)


class StrategySignal(RecordBase):
    __tablename__ = "strategy_signals"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    timeframe: Mapped[str | None] = mapped_column(String(8))
    signal_type: Mapped[str] = mapped_column(String(16), nullable=False)
    strength: Mapped[Decimal | None] = mapped_column(DecimalType())
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSON_TYPE)
    # Market regime when the signal was generated (Phase 11); nullable.
    regime: Mapped[str | None] = mapped_column(String(32), index=True)


class StrategyDecision(RecordBase):
    __tablename__ = "strategy_decisions"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("strategy_signals.id"), index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str | None] = mapped_column(String(8))
    proposed_entry: Mapped[Decimal | None] = mapped_column(DecimalType())
    proposed_stop: Mapped[Decimal | None] = mapped_column(DecimalType())
    proposed_target: Mapped[Decimal | None] = mapped_column(DecimalType())
    rationale: Mapped[str | None] = mapped_column(String(512))
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    # Market regime at decision time (Phase 11); nullable.
    regime: Mapped[str | None] = mapped_column(String(32), index=True)


class RiskDecision(RecordBase):
    """Outcome of the deterministic risk engine for a proposed trade."""

    __tablename__ = "risk_decisions"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    strategy_decision_id: Mapped[str | None] = mapped_column(
        ForeignKey("strategy_decisions.id"), index=True
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reject_reason: Mapped[str | None] = mapped_column(String(48))
    requested_risk: Mapped[Decimal | None] = mapped_column(DecimalType())
    approved_quantity: Mapped[Decimal | None] = mapped_column(DecimalType())
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalType())
    account_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)


class AccountSnapshot(RecordBase):
    __tablename__ = "account_snapshots"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    equity: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    balance: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    realized_pnl_today: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    open_positions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)


class PerformanceSnapshot(RecordBase):
    __tablename__ = "performance_snapshots"

    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    net_profit: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    gross_profit: Mapped[Decimal] = mapped_column(
        DecimalType(), nullable=False, default=Decimal("0")
    )
    gross_loss: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    total_fees: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    trade_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    win_rate: Mapped[Decimal | None] = mapped_column(DecimalType())
    expectancy: Mapped[Decimal | None] = mapped_column(DecimalType())
    expectancy_r: Mapped[Decimal | None] = mapped_column(DecimalType())
    profit_factor: Mapped[Decimal | None] = mapped_column(DecimalType())
    max_drawdown: Mapped[Decimal | None] = mapped_column(DecimalType())
    max_drawdown_pct: Mapped[Decimal | None] = mapped_column(DecimalType())


class AuditEvent(RecordBase):
    __tablename__ = "audit_events"

    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="info")
    message: Mapped[str] = mapped_column(String(1024), nullable=False)
    trading_mode: Mapped[str | None] = mapped_column(String(16))
    context: Mapped[dict | None] = mapped_column(JSON_TYPE)


class ConfigSnapshot(RecordBase):
    """A point-in-time capture of the *safe public* configuration.

    Only non-secret config is ever stored here; the repository rejects any
    secret-like keys (see ``ConfigSnapshotRepository``).
    """

    __tablename__ = "config_snapshots"

    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    config: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)


class GateAReport(RecordBase):
    """A stored Gate A (backtest→paper) validation result for one strategy.

    Written by the offline ``run_gate_a`` job and read (read-only) by the dashboard. It
    is **research evidence**, never an authorization: a ``passed`` row does not enable a
    strategy for paper/demo/live (promotion stays a manual ``validation_status`` change).
    """

    __tablename__ = "gate_a_reports"

    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    window_start: Mapped[datetime | None] = mapped_column(UTCDateTime())
    window_end: Mapped[datetime | None] = mapped_column(UTCDateTime())
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_version: Mapped[str | None] = mapped_column(String(32))
    config_version: Mapped[str | None] = mapped_column(String(32))
    # Full-window (in+out) summary.
    trade_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    net_profit: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False, default=Decimal("0"))
    expectancy_r: Mapped[Decimal | None] = mapped_column(DecimalType())
    profit_factor: Mapped[Decimal | None] = mapped_column(DecimalType())
    max_drawdown_pct: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Out-of-sample summary (the Gate A evidence).
    oos_trade_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oos_net_profit: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_expectancy_r: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_profit_factor: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_max_drawdown_pct: Mapped[Decimal | None] = mapped_column(DecimalType())
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    report: Mapped[dict | None] = mapped_column(JSON_TYPE)


class FundingRateRecord(RecordBase):
    """A perpetual-futures funding settlement (public reference data).

    Mirrors :class:`MarketKline`: public, no order/decision; ``bot_instance_id`` records
    provenance while the natural key ``(exchange, symbol, funding_time)`` is unique so the
    carry research jobs can re-ingest idempotently via upsert.
    """

    __tablename__ = "funding_rates"

    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    funding_time: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    rate: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    interval_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    source: Mapped[dict | None] = mapped_column(JSON_TYPE)

    __table_args__ = (
        UniqueConstraint("exchange", "symbol", "funding_time", name="uq_funding_rates_natural_key"),
        Index("ix_funding_rates_series", "exchange", "symbol", "funding_time"),
    )


class CarryReport(RecordBase):
    """A stored funding/basis **carry** research result (slice 1/3 of the carry direction).

    Written by the offline ``run_funding_carry`` / ``run_basis_carry`` jobs and read
    read-only by the dashboard. Like :class:`GateAReport` it is **research evidence**, never
    an authorization: a positive ``edge_positive`` row does not enable carry for
    paper/demo/live (promotion stays a manual gate-controlled change). ``report_type`` is
    ``"funding"`` (perp-leg only) or ``"basis"`` (two-leg delta-neutral). The full analyzer
    output is preserved in ``report``; the columns are the headline figures for listing.
    """

    __tablename__ = "carry_reports"

    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    report_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    window_start: Mapped[datetime | None] = mapped_column(UTCDateTime())
    window_end: Mapped[datetime | None] = mapped_column(UTCDateTime())
    n_settlements: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    interval_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    years: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Headline annualized net yield (slice1 static_net / slice3 total_net).
    net_annualized: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Adverse-exit stress net yield (basis report only; null for funding-only).
    net_annualized_stress: Mapped[Decimal | None] = mapped_column(DecimalType())
    edge_positive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Whether the edge survives the stress case (basis report only).
    edge_positive_stress: Mapped[bool | None] = mapped_column(Boolean)
    report: Mapped[dict | None] = mapped_column(JSON_TYPE)


class CarryRun(RecordBase):
    """A dashboard-triggered carry **run** (a paper backtest of the carry strategy).

    Distinct from :class:`CarryReport` (closed-form research): this is a strategy → risk →
    paper-broker run over real funding/price history, launched from the dashboard as a
    background job. ``status`` moves queued → running → completed/failed; the headline
    performance columns + the full ``result`` JSON are read back by the dashboard. Paper
    only — no real orders, nothing auto-enabled.
    """

    __tablename__ = "carry_runs"

    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="paper")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    window_start: Mapped[datetime | None] = mapped_column(UTCDateTime())
    window_end: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    events: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opened: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unwound: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    funding_collected: Mapped[Decimal | None] = mapped_column(DecimalType())
    fees_paid: Mapped[Decimal | None] = mapped_column(DecimalType())
    realized_net_pnl: Mapped[Decimal | None] = mapped_column(DecimalType())
    starting_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    ending_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    error: Mapped[str | None] = mapped_column(String(512))
    params: Mapped[dict | None] = mapped_column(JSON_TYPE)
    result: Mapped[dict | None] = mapped_column(JSON_TYPE)


class TradingSession(RecordBase):
    """One trading run (paper / shadow / demo / live) — the unit of analytics isolation.

    Every operational record (trade, order, fill, signal, decision, snapshot) carries this
    ``session_id`` so a run's results never mix with another run's, and never mix backtest with
    paper with demo with live. Opened when a loop starts, closed when it stops.
    """

    __tablename__ = "trading_sessions"

    session_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True, unique=True)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    label: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    strategy_name: Mapped[str | None] = mapped_column(String(64))
    strategy_version: Mapped[str | None] = mapped_column(String(32))
    config_version: Mapped[str | None] = mapped_column(String(32))
    symbols: Mapped[dict | None] = mapped_column(JSON_TYPE)  # list of symbols
    timeframe: Mapped[str | None] = mapped_column(String(8))
    starting_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    ending_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    notes: Mapped[str | None] = mapped_column(String(512))


class StrategyExperiment(RecordBase):
    """A dashboard-triggered strategy backtest on the **multi-symbol combined** base.

    One experiment = one strategy (a family member) + a config, run across a basket of symbols;
    the headline columns hold the **combined** (across-symbols) metrics so experiments are
    directly comparable, and ``result`` carries the full combined + per-symbol breakdown.
    Research evidence only — a good result does NOT enable the strategy for demo/live.
    """

    __tablename__ = "strategy_experiments"

    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", index=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    family: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    # Set for an individual variant *screen* run (maps the result back to a variant); null else.
    variant: Mapped[str | None] = mapped_column(String(64), index=True)
    config_version: Mapped[str | None] = mapped_column(String(32))
    symbols: Mapped[dict | None] = mapped_column(JSON_TYPE)  # list of symbols (basket)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False, default="1h")
    window_start: Mapped[datetime | None] = mapped_column(UTCDateTime())
    window_end: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    starting_equity: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Live fraction (0..1) of the backtest done — drives the per-run progress bar while running.
    progress: Mapped[float | None] = mapped_column(Float)
    # Combined (across-symbols) headline metrics — the comparison columns.
    trade_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    net_profit: Mapped[Decimal | None] = mapped_column(DecimalType())
    profit_factor: Mapped[Decimal | None] = mapped_column(DecimalType())
    expectancy_r: Mapped[Decimal | None] = mapped_column(DecimalType())
    win_rate: Mapped[Decimal | None] = mapped_column(DecimalType())
    max_drawdown_pct: Mapped[Decimal | None] = mapped_column(DecimalType())
    # Out-of-sample (validation gate) on the COMBINED multi-symbol metrics.
    oos_passed: Mapped[bool | None] = mapped_column(Boolean)
    oos_trade_count: Mapped[int | None] = mapped_column(Integer)
    oos_net_profit: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_expectancy_r: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_profit_factor: Mapped[Decimal | None] = mapped_column(DecimalType())
    oos_max_drawdown_pct: Mapped[Decimal | None] = mapped_column(DecimalType())
    error: Mapped[str | None] = mapped_column(String(512))
    config: Mapped[dict | None] = mapped_column(JSON_TYPE)
    result: Mapped[dict | None] = mapped_column(JSON_TYPE)


class MarketKline(RecordBase):
    """A normalized OHLCV candle (Phase 3, public market data).

    Public reference data: no order, no decision. ``bot_instance_id`` (from
    :class:`RecordBase`) records which instance ingested the row for provenance,
    while the natural key ``(exchange, symbol, timeframe, open_time)`` is unique so
    duplicates are handled deterministically via upsert.
    """

    __tablename__ = "market_klines"

    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    open_time: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    close_time: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    open: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    high: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    low: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    close: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    volume: Mapped[Decimal] = mapped_column(DecimalType(), nullable=False)
    turnover: Mapped[Decimal | None] = mapped_column(DecimalType())
    source: Mapped[dict | None] = mapped_column(JSON_TYPE)

    __table_args__ = (
        UniqueConstraint(
            "exchange", "symbol", "timeframe", "open_time", name="uq_market_klines_natural_key"
        ),
        Index("ix_market_klines_series", "exchange", "symbol", "timeframe", "open_time"),
    )


class BotControlState(RecordBase):
    """Operational control flags for one instance (Phase 7 dashboard controls).

    A single row per ``bot_instance_id`` holds pause / emergency-stop state that the
    dashboard mutates and a trading loop would consult. Persisting it keeps the
    control state durable across restarts and observable in the dashboard.
    """

    __tablename__ = "bot_control_state"

    new_entries_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    emergency_stop_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Pauses the experiment worker (no new backtests start); durable across restarts.
    experiments_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    flatten_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (UniqueConstraint("bot_instance_id", name="uq_bot_control_state_instance"),)


class CandidateEvent(RecordBase):
    """One generated candidate signal - executed, rejected, or skipped (CLAUDE.md §11-§12).

    One row == one candidate, regardless of whether it was traded. This is the dataset the scoring
    and ML layers must learn from: training only on executed trades is a biased subset that can
    never learn which candidate among several simultaneous signals was best. Decision-time fields
    are populated when the candidate is generated; the ``*_R`` / ``hit_stop_first`` / outcome
    labels are filled later by *independent* simulation of each candidate and stay ``None`` until
    then. Field names follow the spec verbatim (hence the ``_R`` suffixes).
    """

    __tablename__ = "candidate_events"

    session_id: Mapped[str | None] = mapped_column(String(32), index=True)
    candidate_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_module: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    trading_mode: Mapped[str | None] = mapped_column(String(16))

    # Planned trade geometry (decision time).
    entry_planned: Mapped[Decimal | None] = mapped_column(DecimalType())
    stop_planned: Mapped[Decimal | None] = mapped_column(DecimalType())
    tp_planned: Mapped[Decimal | None] = mapped_column(DecimalType())
    risk_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    rr_planned: Mapped[Decimal | None] = mapped_column(DecimalType())

    # Regime snapshot (decision time).
    active_regime: Mapped[str | None] = mapped_column(String(32))
    regime_confidence: Mapped[Decimal | None] = mapped_column(DecimalType())
    trend_score: Mapped[Decimal | None] = mapped_column(DecimalType())
    range_score: Mapped[Decimal | None] = mapped_column(DecimalType())
    breakout_score: Mapped[Decimal | None] = mapped_column(DecimalType())
    chop_score: Mapped[Decimal | None] = mapped_column(DecimalType())

    # Cross-sectional / quality features (decision time; None until the feature pipeline lands).
    relative_strength_rank_1h: Mapped[int | None] = mapped_column(Integer)
    relative_strength_rank_4h: Mapped[int | None] = mapped_column(Integer)
    volume_rank: Mapped[int | None] = mapped_column(Integer)
    volatility_percentile: Mapped[Decimal | None] = mapped_column(DecimalType())
    liquidity_rank: Mapped[int | None] = mapped_column(Integer)
    setup_quality: Mapped[Decimal | None] = mapped_column(DecimalType())
    trigger_quality: Mapped[Decimal | None] = mapped_column(DecimalType())

    # Scores (decision time).
    rules_score: Mapped[Decimal | None] = mapped_column(DecimalType())
    ml_expected_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    ml_probability_positive_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    ml_probability_stop_first: Mapped[Decimal | None] = mapped_column(DecimalType())
    hybrid_score: Mapped[Decimal | None] = mapped_column(DecimalType())

    # Selection bookkeeping.
    selection_status: Mapped[str | None] = mapped_column(String(32), index=True)
    selected_for_execution: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    hard_rejection_reason: Mapped[str | None] = mapped_column(String(40))
    feature_snapshot: Mapped[dict | None] = mapped_column(JSON_TYPE)

    # Outcome labels (filled by independent simulation; None at generation time).
    outcome_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    MFE_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    MAE_R: Mapped[Decimal | None] = mapped_column(DecimalType())
    hit_stop_first: Mapped[bool | None] = mapped_column(Boolean)
    positive_R: Mapped[bool | None] = mapped_column(Boolean)
    time_to_exit: Mapped[int | None] = mapped_column(Integer)


class ResearchWorkflowRun(RecordBase):
    """A dashboard-controlled research workflow run (P2B).

    The full dependency-locked workflow state (per-step status, artifacts, gate results) lives in
    ``state`` JSON; the scalar columns are for listing/filtering. Research-only - no orders are
    ever placed from a workflow run, and later ML/trading steps stay locked until evidence gates
    pass (see ``research/workflow.py``).
    """

    __tablename__ = "research_workflow_runs"

    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="NOT_STARTED")
    current_step: Mapped[str | None] = mapped_column(String(32))
    input_data_path: Mapped[str | None] = mapped_column(String(512))
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    state: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)


class ResearchWorkflowJob(RecordBase):
    """A durable background job for one research workflow step (P2C).

    Long steps run off the HTTP request through a background worker; this row carries the job's
    status, progress, heartbeat, cancel flag, and (on completion) its artifacts/gate results in the
    ``state`` JSON. Research-only - a job never places an order.
    """

    __tablename__ = "research_workflow_jobs"

    job_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    step_id: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="QUEUED", index=True)
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    error_message: Mapped[str | None] = mapped_column(String(1024))
    state: Mapped[dict] = mapped_column(JSON_TYPE, nullable=False)


# Composite index examples for common query patterns (instance + symbol).
Index("ix_orders_instance_symbol", Order.bot_instance_id, Order.symbol)
Index("ix_closed_trades_instance_symbol", ClosedTrade.bot_instance_id, ClosedTrade.symbol)
Index("ix_candidate_events_instance_symbol", CandidateEvent.bot_instance_id, CandidateEvent.symbol)
