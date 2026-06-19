# Data Model (Opus) — Phase 2

> **Claude Opus implementation.** Status: **implemented (Phase 2)**. This covers
> persistence of operational *records* only — no execution logic, no order
> placement, no exchange contact.

## Stack

- **PostgreSQL** (production), **SQLAlchemy 2.x** ORM, **Alembic** migrations.
- Tests run against an on-disk **SQLite** database by default and against
  PostgreSQL when `TEST_DATABASE_URL` is set.

## Decimal-safe storage

All money / price / quantity / fee / P&L / risk columns use the custom
`DecimalType` (`src/crypto_trading_bot/db/types.py`):

- **PostgreSQL** → `NUMERIC(38, 18)` (exact decimal).
- **SQLite** → `VARCHAR(80)` storing a fixed-point string, round-tripped through
  `Decimal`, to avoid SQLite's lossy `REAL` numeric affinity.

Either way a value written as `Decimal` is read back as an **equal `Decimal`** —
verified down to `1e-18` and for negative values in `tests/test_repositories.py`.

JSON columns use `JSONB` on PostgreSQL and `JSON` elsewhere.

## Shared record base

Every table inherits three columns from `RecordBase`
(`src/crypto_trading_bot/db/base.py`):

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `VARCHAR(32)` PK | opaque uuid4 hex, portable across backends |
| `bot_instance_id` | `VARCHAR(64)` NOT NULL, indexed | **A/B/C isolation** — required on every record |
| `created_at` | `TIMESTAMPTZ` NOT NULL | UTC creation time |

`bot_instance_id` is `NOT NULL`, so a record can never be written without an
instance tag (enforced by a schema-level test).

> **Multi-pair (Phase 17).** Operational records (`orders`, `fills`, `positions`,
> `closed_trades`, `strategy_signals`, `strategy_decisions`, `risk_decisions`,
> `market_klines`) already carry both **`symbol`** and **`bot_instance_id`**, so multi-pair
> needs **no schema change** — the new `portfolio/` layer (per-symbol config + centralized
> portfolio risk) is a domain/config layer over these symbol-tagged records. Persisting
> per-symbol portfolio *open-risk* and router/portfolio decisions is **(planned)**.

## Tables

| Table | Purpose | Key Decimal columns |
| --- | --- | --- |
| `orders` | order records (client/exchange ids, status, mode) | `price`, `stop_price`, `quantity`, `filled_quantity` |
| `fills` | executions against an order (FK → `orders`) | `price`, `quantity`, `fee` |
| `positions` | open/closed position state | `quantity`, `entry_price`, `leverage`, `liquidation_price`, `unrealized_pnl`, `realized_pnl` |
| `closed_trades` | realized trade economics | `gross_pnl`, `fees`, `funding`, `net_pnl`, `initial_risk`, `r_multiple`, `planned_rr`, `realized_rr`, `regime` |
| `strategy_signals` | raw strategy signals (+ JSON payload) | `strength`, `regime` |
| `strategy_decisions` | enter/skip/exit proposals (FK → `strategy_signals`) | `proposed_entry`, `proposed_stop`, `proposed_target`, `regime` |
| `risk_decisions` | deterministic risk-engine outcomes (FK → `strategy_decisions`) | `requested_risk`, `approved_quantity`, `stop_price`, `account_equity` |
| `account_snapshots` | equity/balance snapshots | `equity`, `balance`, `unrealized_pnl`, `realized_pnl_today` |
| `performance_snapshots` | rolled-up analytics | `net_profit`, `gross_profit`, `gross_loss`, `total_fees`, `win_rate`, `expectancy`, `expectancy_r`, `profit_factor`, `max_drawdown`, `max_drawdown_pct` |
| `audit_events` | operational audit log (+ JSON context) | — |
| `config_snapshots` | point-in-time **safe** config (JSON) | — |
| `market_klines` | **Phase 3** public OHLCV klines (+ JSON `source`) | `open`, `high`, `low`, `close`, `volume`, `turnover` |
| `gate_a_reports` | stored Gate A backtest evidence per strategy (+ JSON `report`) | `net_profit`, `expectancy_r`, `profit_factor`, `max_drawdown_pct`, `oos_*` |

`reject_reason` on `risk_decisions` stores a `domain.enums.RejectReason` value.
Enum-like fields (`side`, `status`, `trading_mode`, …) are stored as their string
values for portability.

> Operational-record tables describe data the bot will write in later phases.
> Population of orders/fills/positions happens once paper/shadow (Phase 6) and demo
> execution (Phase 8) land. `market_klines` is populated now (Phase 3) from
> **public** market data.

> **Backtest records (Phase 10) are in-memory, not DB rows.** The `BacktestTrade`
> object also carries `funding`, `strategy_name`, `strategy_version`,
> `config_version`, and `regime`; `net_pnl` is after fees + spread + slippage +
> funding, and `r_multiple` is `net_pnl / initial_risk` (or `null`).

> **Regime columns (Phase 11).** Migration `0004_regime_columns` adds a nullable,
> indexed `regime` (String 32) column to `strategy_signals`, `strategy_decisions`, and
> `closed_trades`. It holds a `domain.enums.MarketRegime` value classified at the
> **decision bar** by the rule-based detector (deterministic, no-look-ahead). It is
> `NULL` for legacy rows and whenever no detector is wired into the runner/engine — the
> regime layer *labels* records, it never gates execution (the risk engine remains the
> sole authority). See `docs/strategy_contract.md` for the regime catalogue.

## Trading sessions: `trading_sessions` (run isolation)

The unit of **analytics isolation**: one row per trading *run* (a paper / shadow / demo / live
loop), so a run's results never mix with another run's, and backtest ≠ paper ≠ demo ≠ live.

| Column | Type | Notes |
| --- | --- | --- |
| `session_id` | `VARCHAR(32)` | unique run id, referenced by every operational record |
| `trading_mode` | `VARCHAR(16)` | `paper` / `shadow` / `bybit_demo` / `live_mainnet` |
| `status` | `VARCHAR(16)` | `active` while running, `closed` when the loop ends |
| `strategy_name` / `strategy_version` / `config_version` | text | what produced the run |
| `symbols` | JSON | basket traded |
| `starting_equity` / `ending_equity` | `DecimalType` | equity at open / close |
| `started_at` / `ended_at` | `UTCDateTime` | run window |

- **Every** operational record (`orders`, `fills`, `positions`, `closed_trades`,
  `strategy_signals`, `strategy_decisions`, `risk_decisions`, `account_snapshots`) gains a
  nullable, indexed `session_id`. `OperationalRecorder` stamps it on all writes;
  `run_trading_session` opens the session, then closes it with the final equity.
- The dashboard scopes **every** analytics/list query to a selected run (`?session_id=`), a mode
  (`?mode=`), or "all" — see `DashboardService._apply_scope`. The `__none__` sentinel selects
  legacy/untagged rows. Backtests stay isolated separately as `strategy_experiments`.

## Market data: `market_klines` (Phase 3)

Normalized public OHLCV candles. Public reference data — no order, no decision.

| Column | Type | Notes |
| --- | --- | --- |
| `exchange` | `VARCHAR(16)` | e.g. `bybit` |
| `symbol` | `VARCHAR(32)` | e.g. `ETHUSDT` |
| `timeframe` | `VARCHAR(8)` | `1m` / `5m` / `15m` / `1h` |
| `open_time` / `close_time` | `UTCDateTime` | timezone-aware UTC (see below) |
| `open` / `high` / `low` / `close` / `volume` / `turnover` | `DecimalType` | exact decimal |
| `source` | JSON | provenance metadata (provider, category, interval) |

- **Natural key** `(exchange, symbol, timeframe, open_time)` is a unique
  constraint, so duplicate klines are handled deterministically: re-ingestion
  upserts the existing row instead of inserting a duplicate.
- `bot_instance_id` (from `RecordBase`) records the ingesting instance for
  provenance; the natural key is shared, public, and instance-independent.
- **`UTCDateTime`** (in `db/types.py`) keeps timestamps timezone-aware UTC on every
  backend — SQLite does not preserve `tzinfo`, so this type re-attaches UTC on read
  and rejects naive datetimes on write. This makes stored klines replayable
  deterministically with consistent UTC timestamps.

> **OHLCV alone is not sufficient** for realistic 1m execution. Realistic 1m fills
> later require spread, best bid/ask, trades, and/or order-book data; with OHLCV,
> ambiguous intrabar stop/target hits must be treated conservatively.

## No secrets in the database

Repositories never store secrets:

- `ConfigSnapshotRepository.record_safe_config()` only accepts non-secret config
  and calls `assert_no_secret_keys`, which rejects any `SecretStr` value and any
  non-empty string under a secret-like key (`api_key`, `password`, `database_url`,
  `token`, the acknowledgement phrase, …). Boolean indicators such as
  `has_database_url` are allowed.
- `AuditEventRepository.record()` applies the same guard to its `context`.
- `Settings.safe_public_config()` (the intended input) excludes the database URL
  and all credentials, exposing only booleans about whether they are configured.

## Repositories

`src/crypto_trading_bot/db/repositories.py` provides a generic
`BaseRepository[Model]` (`create` / `get` / `update` / `list` / `count`, all
scoped by `bot_instance_id`) plus per-table repositories with a few helpers
(`OrderRepository.get_by_client_order_id`, `FillRepository.for_order`,
`PositionRepository.open_positions`, `AuditEventRepository.by_type`).

## Migrations

- `migrations/versions/0001_initial.py` creates the full schema using
  `DecimalType` / `json_type()` so DDL is dialect-correct on both backends.
- `0002_market_klines`, `0003_bot_control_state`, `0004_regime_columns`
  (nullable indexed `regime` on signals/decisions/closed trades), and
  `0005_gate_a_reports` (the `gate_a_reports` table) extend it; each has a tested
  `downgrade()`.
- `alembic check` reports **no drift** between the migrations and the ORM models.
- The DB URL is supplied at runtime from `Settings` (`DATABASE_URL`) or, in tests,
  via `Config.set_main_option("sqlalchemy.url", …)`; it is never committed to
  `alembic.ini`.
