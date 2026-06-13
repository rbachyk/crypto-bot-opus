# Data Model (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned (Phase 2)** — not implemented.

This will define the PostgreSQL schema and SQLAlchemy/SQLModel models for
operational records (orders, fills, positions, trades, equity snapshots, risk
state, market-data cache). Every row carries `bot_instance_id` for A/B/C isolation.
Money/price/quantity/fee/P&L columns use `Decimal`/`NUMERIC`. No persistence exists
yet.
