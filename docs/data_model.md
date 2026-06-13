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

## Tables

| Table | Purpose | Key Decimal columns |
| --- | --- | --- |
| `orders` | order records (client/exchange ids, status, mode) | `price`, `stop_price`, `quantity`, `filled_quantity` |
| `fills` | executions against an order (FK → `orders`) | `price`, `quantity`, `fee` |
| `positions` | open/closed position state | `quantity`, `entry_price`, `leverage`, `liquidation_price`, `unrealized_pnl`, `realized_pnl` |
| `closed_trades` | realized trade economics | `gross_pnl`, `fees`, `funding`, `net_pnl`, `initial_risk`, `r_multiple`, `planned_rr`, `realized_rr` |
| `strategy_signals` | raw strategy signals (+ JSON payload) | `strength` |
| `strategy_decisions` | enter/skip/exit proposals (FK → `strategy_signals`) | `proposed_entry`, `proposed_stop`, `proposed_target` |
| `risk_decisions` | deterministic risk-engine outcomes (FK → `strategy_decisions`) | `requested_risk`, `approved_quantity`, `stop_price`, `account_equity` |
| `account_snapshots` | equity/balance snapshots | `equity`, `balance`, `unrealized_pnl`, `realized_pnl_today` |
| `performance_snapshots` | rolled-up analytics | `net_profit`, `gross_profit`, `gross_loss`, `total_fees`, `win_rate`, `expectancy`, `expectancy_r`, `profit_factor`, `max_drawdown`, `max_drawdown_pct` |
| `audit_events` | operational audit log (+ JSON context) | — |
| `config_snapshots` | point-in-time **safe** config (JSON) | — |

`reject_reason` on `risk_decisions` stores a `domain.enums.RejectReason` value.
Enum-like fields (`side`, `status`, `trading_mode`, …) are stored as their string
values for portability.

> These models describe data the bot will write in later phases. Population of
> orders/fills/positions happens once paper/shadow (Phase 6) and demo execution
> (Phase 8) land — **(planned)**.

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
- `alembic check` reports **no drift** between the migration and the ORM models.
- The DB URL is supplied at runtime from `Settings` (`DATABASE_URL`) or, in tests,
  via `Config.set_main_option("sqlalchemy.url", …)`; it is never committed to
  `alembic.ini`.
