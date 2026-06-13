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
| 2 | PostgreSQL, migrations, repositories, operational records | ⬜ Planned |
| 3 | Bybit historical + live **public** market data, quality checks | ⬜ Planned |
| 4 | Baseline backtester, strategy interface, cost/fill model, metrics | ⬜ Planned |
| 5 | Deterministic risk engine, sizing, loss limits, stale/spread filters | ⬜ Planned |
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

## Explicitly out of scope right now

Database persistence, market-data ingestion, backtester, risk-sizing engine,
paper/shadow execution, exchange execution, Bybit private API, order placement,
dashboard implementation, machine learning, and additional strategies. These are
**(planned)** for later phases.

## Working protocol (per task)

1. Read `CLAUDE.md`. 2. Inspect repo state. 3. Identify the phase. 4. Don't jump
ahead. 5. Plan a small slice. 6. Implement. 7. Add/update tests. 8. Run
tests/lint/types. 9. Update docs if behavior changed. 10. Summarize changes,
decisions, tests, failures, limitations, acceptance, and the next task.

## Recommended next task

**Phase 2 — Database & persistence**: introduce PostgreSQL, Alembic migrations, and
repositories for operational records, with `bot_instance_id` on every row and clean
isolation from the Codex/Claude instances (separate DB/credentials).
