# Implementation Plan & Phase Roadmap

> **This is the Claude Opus implementation** of `crypto-trading-bot`. The Codex
> (`crypto-trading-bot-codex`) and Claude (`crypto-trading-bot-claude`)
> implementations are separate codebases and instances.

This document tracks the phased roadmap. **Nothing beyond Phase 1 is implemented.**
Planned functionality is explicitly marked **(planned)** and must not be assumed
present.

## Guiding objective

> Trade only when expected edge **after fees, spread, slippage, funding, and risk
> checks** is positive and risk is acceptable.

Trade count is never a target. Prefer **no trade** over violating risk.

## Phase status

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | Repo setup, master plan, architecture/safety/A-B-C/VPS docs | ✅ Done |
| 1 | Skeleton, typed settings, logging, domain models, safety tests | ✅ Done |
| 2 | PostgreSQL, migrations, repositories, operational records | ✅ Done |
| 3 | Bybit historical + live **public** market data, quality checks | ✅ Done |
| 4 | Baseline backtester, strategy interface, cost/fill model, metrics | ✅ Done |
| 5 | Deterministic risk engine, sizing, loss limits, stale/spread filters | ✅ Done |
| 6 | Paper & shadow trading (no real exchange orders) | ⬜ Planned |
| 7 | Authenticated dashboard v1, analytics, equity curve, protected controls | ⬜ Planned |
| 8 | Bybit **demo** execution, order lifecycle, reconciliation, flatten | ⬜ Planned |
| 9 | VPS deployment, Docker Compose, Caddy/Cloudflare, localhost-only ports | ⬜ Planned |
| 10+ | Walk-forward, regime router, controlled learning, multi-pair, mainnet prep | ⬜ Planned |

## What Phase 0 delivered

- `docs/`: this plan plus `architecture.md`, `safety.md`, `ab_comparison.md`,
  `vps_caddy_cloudflare.md` (and placeholder stubs for later-phase docs).
- Repository scaffold, `.gitignore`, `.env.example`, `README.md`, `pyproject.toml`.

## What Phase 1 delivered

- `src/crypto_trading_bot/config/settings.py` — typed `Settings` (Pydantic v2 +
  pydantic-settings) with **all required settings** and safety validation enforced
  at construction time.
- `src/crypto_trading_bot/logging_config.py` — structured logging (structlog),
  every record tagged with `bot_instance_id`.
- `src/crypto_trading_bot/domain/` — `Environment`, `TradingMode`, `OrderSide`,
  `RejectReason` enums and lightweight `GateContext`/`GateResult` models.
- `src/crypto_trading_bot/safety/` — deterministic `evaluate_entry_gates` (emergency
  stop, trading disabled, paused entries, disconnected exchange, stale data) and
  order-ownership checks (`CBOT_OPUS` accepted; `CBOT_CODEX`/`CBOT_CLAUDE` rejected).
- `src/crypto_trading_bot/cli.py` — validates config and prints safe public status;
  never places orders.
- `tests/` — safety suite covering mainnet gates, conservative $100 defaults,
  emergency stop / stale data gates, instance isolation, order ownership, dashboard
  auth requirements, and secret hygiene.

### Money & types

All money/price/quantity/fee/risk values use `decimal.Decimal`. Secrets use
`SecretStr` and never appear in logs or `safe_public_config()`.

## What Phase 2 delivered

- `src/crypto_trading_bot/db/` — SQLAlchemy 2.x persistence:
  - `base.py` (`Base`, `RecordBase` with `id`/`bot_instance_id`/`created_at`),
  - `types.py` (`DecimalType` — `NUMERIC(38,18)` on Postgres, lossless text on
    SQLite — and `json_type()`),
  - `models.py` (orders, fills, positions, closed_trades, strategy_signals,
    strategy_decisions, risk_decisions, account_snapshots, performance_snapshots,
    audit_events, config_snapshots),
  - `session.py` (`Database` engine/session helper),
  - `repositories.py` (generic + per-table repositories; secret-rejecting config
    and audit writes).
- `migrations/` + `alembic.ini` — Alembic env and `0001_initial` baseline
  migration; DB URL injected at runtime (never committed). `alembic check` shows
  no drift vs. the ORM models.
- `Settings` gained `DATABASE_URL` (a `SecretStr`, excluded from
  `safe_public_config()`) and `DATABASE_ECHO`; `database_dsn()` accessor added.
- Tests: migrations up/down, repository CRUD, Decimal precision (to `1e-18`,
  incl. negatives), `bot_instance_id` presence + `NOT NULL` enforcement, audit
  store/query, secret-hygiene on persistence, and a Phase 0/1 safety regression
  suite. Verified on both SQLite and PostgreSQL.

## What Phase 3 delivered

- `src/crypto_trading_bot/domain/market_data.py` — `Exchange`, `Timeframe`
  (1m/5m/15m/1h with ms + Bybit-interval helpers), `validate_symbol`, UTC helpers,
  and an immutable, self-validating `Kline` (tz-aware UTC, OHLC sanity checks).
- `src/crypto_trading_bot/exchange/` — `PublicMarketDataClient` ABC and
  `BybitPublicMarketData` adapter using only the **public** `/v5/market/kline`
  endpoint (no API key, no orders); HTTP client injectable for offline tests.
- `src/crypto_trading_bot/data/` — `MarketKlineRepository` (deterministic upsert
  de-dup), quality checks (`find_gaps`, duplicates, `is_stale`/`klines_are_stale`,
  `assess_quality`), `MarketDataReplayer` (deterministic replay), and
  `HistoricalKlineDownloader` (paginated, idempotent).
- Persistence: new `market_klines` table (`MarketKline`) with a unique natural key
  `(exchange, symbol, timeframe, open_time)`; new `UTCDateTime` column type keeps
  timestamps UTC-aware on SQLite too. Migration `0002_market_klines`
  (`alembic check` shows no drift).
- Scripts: `scripts/download_history.py`, `scripts/validate_market_data.py`.
- Tests: payload mapping, store/read, duplicate handling, gap detection, staleness,
  deterministic replay, invalid symbol/timeframe rejection, no-credentials proof,
  plus a Phase 0/1/2 regression. Verified on SQLite and PostgreSQL.

> **OHLCV alone is not sufficient** for realistic 1m execution. When a candle's
> stop and target are both touched and intrabar order is unknown, later phases must
> use conservative assumptions or mark the result ambiguous — never optimistic
> fills. Realistic 1m execution will need spread, best bid/ask, trades, and/or
> order-book data beyond OHLCV.

## What Phase 4 delivered

- `src/crypto_trading_bot/strategies/` — `Strategy` ABC + `Signal`/`SignalType`
  (deterministic, propose-only), and one baseline `MovingAverageTrendPullback`
  (trend filter + pullback entry). **Baseline for validation only — not a
  profitability claim.**
- `src/crypto_trading_bot/backtest/` — `BacktestEngine` (single-position,
  long/short, next-bar-open fills, conservative intrabar ambiguity → stop),
  `ConservativeCostModel` (adverse-only fees/spread/slippage), `BacktestConfig`,
  `BacktestTrade`/`ExitReason`, and candle `sources` (repository + JSON fixture
  fallback that reuses the validated Phase 3 `Kline`).
- `src/crypto_trading_bot/analytics/metrics.py` — deterministic, after-cost
  metrics: net/gross profit & loss, fees, slippage, win rate, avg win/loss,
  planned vs realized RR, R multiple, expectancy, expectancy in R, profit factor,
  equity curve, drawdown curve, max drawdown (% too), streaks, holding time.
- `scripts/run_backtest.py` — runs the baseline over stored or fixture candles;
  prints metrics + trade log and a "does not prove live profitability" note.
- Tests: metric formulas, profit factor, expectancy (+ in R), R multiple,
  drawdown, deterministic equity curve, conservative intrabar conflict, fees &
  slippage affecting net P&L, deterministic engine output, invalid/empty input,
  deterministic baseline signals, plus a Phase 0/1/2/3 regression.

> **Phase 4 builds the backtest *framework*, not a profitable strategy.** Positive
> backtest results do **not** prove live profitability. It uses no risk engine,
> no paper/shadow/demo/live trading, no Bybit private API, and places no orders.

## What Phase 5 delivered

- `src/crypto_trading_bot/risk/` — the deterministic `RiskEngine`, the **final
  authority** over trade proposals:
  - `models.py` — `TradeProposal` (+ `from_signal` integration), `AccountState`,
    `MarketConditions`, `SymbolRules` (stubbed exchange metadata), and an
    explainable `RiskDecision` (always tagged `bot_instance_id=opus`).
  - `config.py` — `RiskConfig` with conservative ~$100 defaults; capital/loss/
    leverage limits pulled from `Settings` via `from_settings`.
  - `engine.py` — risk-at-stop sizing + the full ordered `RejectReason` check
    sequence; leverage-capped sizing; min-order-size → rejection (never up-size).
- `PositionSide` enum added to `domain.enums`.
- Tests (`tests/risk/`, `tests/test_phase5_safety_regression.py`): a valid trade is
  approved; every rejection reason fires; sizing never escalates after losses;
  decisions carry the reason code and `opus`; the mainnet gate blocks unpermitted
  mainnet; plus the Phase 0–4 regression.

> **Phase 5 is the risk engine only.** It is pure and deterministic — no orders, no
> exchange, no Bybit private API, no paper/shadow/demo/live trading, no ML, no new
> strategies. It **never** escalates risk after losses (no martingale/averaging/
> grid/leverage escalation; compounding is a disabled placeholder). Mainnet remains
> disabled by default.

## Explicitly out of scope right now

Paper/shadow execution, exchange execution, Bybit **private** API, order placement,
dashboard implementation, machine learning, and additional strategies. These are
**(planned)** for later phases.

## Working protocol (per task)

1. Read `CLAUDE.md`. 2. Inspect repo state. 3. Identify the phase. 4. Don't jump
ahead. 5. Plan a small slice. 6. Implement. 7. Add/update tests. 8. Run
tests/lint/types. 9. Update docs if behavior changed. 10. Summarize changes,
decisions, tests, failures, limitations, acceptance, and the next task.

## Recommended next task

**Phase 6 — Paper & shadow trading**: a no-real-orders execution layer that turns
risk-approved proposals into simulated (paper) fills and theoretical (shadow) order
intents, tracks positions/equity, and persists operational records — wiring
together strategy → risk engine → simulated execution. **No real exchange orders,
no Bybit private API, mainnet still disabled.**
