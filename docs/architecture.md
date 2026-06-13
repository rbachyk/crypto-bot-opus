# Architecture

> **Claude Opus implementation** of `crypto-trading-bot`. Separate from the Codex
> and Claude implementations. Only Phase 0/1 components exist; everything marked
> **(planned)** is not yet implemented.

## Principles

- **Separation of concerns:** strategy, risk, and execution logic never mix.
- **Deterministic risk authority:** ML may *propose* or *filter* trades, but a
  deterministic risk engine has **final authority** over every order.
- **No hidden global state, no magic constants, no optimistic financial
  assumptions, no broad exception swallowing.**
- **Decimal everywhere** for money, price, quantity, fees, P&L, and risk.
- **Reproducibility:** preserve raw/normalized market data so replay is
  deterministic (later phases).

## Technology

Python 3.11+, `uv`. Pydantic v2 + pydantic-settings, structlog. Planned: FastAPI,
PostgreSQL, SQLAlchemy 2.x / SQLModel, Alembic, pytest, ruff, Docker Compose.
Explicitly avoided: Kubernetes, Kafka, complex microservices, GPU infra, heavy ML
before it is needed.

## Module map (current)

```
src/crypto_trading_bot/
  __init__.py            # package metadata
  cli.py                 # validate config + print SAFE status; never trades
  logging_config.py      # structlog setup; binds bot_instance_id to every record
  config/
    settings.py          # typed Settings + construction-time safety validation
  domain/
    enums.py             # Environment, TradingMode, OrderSide, RejectReason
    models.py            # GateContext, GateResult (frozen dataclasses, no I/O)
  safety/
    gates.py             # evaluate_entry_gates() — deterministic pre-trade gates
    ownership.py         # client-order-ID prefix ownership (instance isolation)
```

### Settings (`config/settings.py`)

Single source of truth for configuration. Loads from environment / `.env`,
validates the safety invariants at construction time (mainnet gates, instance
isolation, order-prefix requirement, dashboard-auth requirement), and exposes
`safe_public_config()` which omits all secrets.

### Domain (`domain/`)

Framework-agnostic enums and frozen dataclasses with no I/O — trivially testable.
`RejectReason` mirrors the full rejection catalogue from `CLAUDE.md` so later
phases (risk engine) map their decisions directly onto it.

### Safety (`safety/`)

`evaluate_entry_gates(GateContext)` is a pure function returning a `GateResult`.
Checks run most-critical-first (emergency stop → trading disabled → entries paused
→ exchange disconnected → stale data). `ownership.py` enforces that the bot only
manages orders carrying its own `ORDER_CLIENT_ID_PREFIX`.

## Trading modes

`backtest` (historical only), `paper` (internal simulation), `shadow` (intents
only, never placed), `bybit_demo` (demo orders only), `live_mainnet` (real orders,
disabled by default, fully gated). See `docs/safety.md`.

## Target runtime topology (planned)

```
                      Cloudflare DNS  (user-managed)
                              │  crypto-bot-opus.datonum.com
                              ▼
                       Caddy (TLS + Basic Auth)
                              │  reverse proxy → 127.0.0.1
              ┌───────────────┴───────────────┐
              ▼                               ▼
   Dashboard (127.0.0.1:8503)        API (127.0.0.1:8003)   ← localhost-only
              │                               │
              ▼                               ▼
        App-level auth                 Risk engine (deterministic, final authority)
                                              │
                              ┌───────────────┼───────────────┐
                              ▼               ▼               ▼
                        Market data     Persistence      Exchange adapter
                        (public)        (PostgreSQL)     (Bybit demo/mainnet)
```

Raw ports are never published; Caddy proxies to localhost-bound ports only.

## Data scope (planned, Phase 3+)

Start symbol `ETHUSDT` (Bybit USDT perpetual). OHLCV 1m/5m/15m/1h, ticker, mark
price, best bid/ask, funding, open interest where available. **OHLCV alone is not
sufficient** for realistic 1m execution: when stop and target are both touched
inside a candle and intrabar order is unknown, use conservative assumptions or mark
the result ambiguous — never optimistic fills.

## A/B/C isolation

Every operational record carries `bot_instance_id`. The Opus instance must not
share API keys, database, dashboard port, logs, Docker volumes, or risk state with
the Codex/Claude instances. See `docs/ab_comparison.md`.
