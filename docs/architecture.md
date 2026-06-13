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
    market_data.py       # Exchange, Timeframe, Kline, validate_symbol (Phase 3)
  safety/
    gates.py             # evaluate_entry_gates() — deterministic pre-trade gates
    ownership.py         # client-order-ID prefix ownership (instance isolation)
  exchange/              # PUBLIC market-data adapters (Phase 3)
    base.py              # PublicMarketDataClient ABC
    bybit.py             # BybitPublicMarketData (public /v5/market/kline only)
  data/                  # market-data services (Phase 3)
    repository.py        # MarketKlineRepository (deterministic upsert de-dup)
    quality.py           # gaps, duplicates, staleness, assess_quality
    replay.py            # MarketDataReplayer (deterministic replay)
    downloader.py        # HistoricalKlineDownloader (paginated, idempotent)
  strategies/            # deterministic strategy interface (Phase 4)
    base.py              # Strategy ABC, Signal, SignalType (propose-only)
    baseline.py          # MovingAverageTrendPullback (validation baseline)
  backtest/              # backtest framework (Phase 4)
    engine.py            # BacktestEngine (next-bar fills, conservative ambiguity)
    costs.py             # ConservativeCostModel (adverse-only fees/spread/slippage)
    models.py            # BacktestConfig, BacktestTrade, ExitReason
    sources.py           # candle sources: repository + JSON fixture fallback
  analytics/             # performance metrics (Phase 4)
    metrics.py           # after-cost metrics, equity curve, drawdown
  db/                    # persistence (Phase 2) incl. market_klines table
scripts/
  download_history.py    # fetch + store public klines (needs DATABASE_URL)
  validate_market_data.py # report duplicates/gaps/staleness for stored klines
  run_backtest.py        # run baseline backtest over stored/fixture candles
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

### Market data (`exchange/`, `data/`) — Phase 3

**Public data only**: the adapter calls Bybit's public `/v5/market/kline`
endpoint, sends **no API key**, places **no orders**, and makes **no trading
decisions**. Flow:

```
BybitPublicMarketData.fetch_klines()  ──▶  domain Kline[]  (validated, UTC)
        (injectable httpx.Client)             │
                                              ▼
HistoricalKlineDownloader  ──▶  MarketKlineRepository.upsert_many()  ──▶  market_klines
        (paginates forward)        (dedup by natural key)                    (PostgreSQL)
                                              │
                MarketDataReplayer.stream() ◀─┘   →  deterministic Kline sequence
```

Determinism: klines are keyed by `(exchange, symbol, timeframe, open_time)` with a
DB unique constraint; re-ingestion upserts in place, and replay orders strictly by
`open_time`, so the same window always yields the same sequence. Quality checks
(`data/quality.py`) are pure functions: duplicate detection, gap detection, and
stale-data detection (with an injected `now`, so it is testable).

### Backtesting (`strategies/`, `backtest/`, `analytics/`) — Phase 4

A deterministic, conservative, candle-based backtester. **Framework only, not a
profitability claim.** No risk engine, no execution, no orders.

```
candles (Kline[])  ──▶  Strategy.evaluate(history)  ──▶  Signal (propose-only)
   (replay or fixture)            │
                                  ▼
                       BacktestEngine.run()        ── next-bar-open fills (no lookahead)
                          │   ConservativeCostModel ── adverse fees/spread/slippage
                          │   intrabar both-touched → STOP (worst case), flag ambiguous
                          ▼
                  BacktestTrade[]  ──▶  analytics.compute_metrics()  ──▶  PerformanceMetrics
                                          (after-cost; equity + drawdown curves)
```

Conservative, deterministic choices: a signal on bar *i*'s close fills at bar
*i+1*'s open; fills are only ever adverse; an ambiguous intrabar stop/target is
resolved to the stop; results are net of fees + spread + slippage; identical input
⇒ identical output. Candles come from the Phase 3 repository or a JSON **fixture**
fallback (same validated `Kline` type — the fallback does not weaken Phase 3).

> **OHLCV backtesting has limitations.** Positive backtest results do **not** prove
> live profitability; realistic 1m execution needs data beyond OHLCV.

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

## Data scope

Start symbol `ETHUSDT` (Bybit USDT perpetual). **Implemented in Phase 3:** public
OHLCV klines for 1m/5m/15m/1h. **Planned:** ticker, mark price, best bid/ask,
funding, and open interest.

**OHLCV alone is not sufficient** for realistic 1m execution: when a candle's stop
and target are both touched and the intrabar order is unknown, later phases must use
conservative assumptions or mark the result ambiguous — never optimistic fills.
Realistic 1m execution will require spread, best bid/ask, trades, and/or order-book
data beyond OHLCV. Raw `source` metadata is preserved on each kline so replay stays
deterministic and auditable.

## A/B/C isolation

Every operational record carries `bot_instance_id`. The Opus instance must not
share API keys, database, dashboard port, logs, Docker volumes, or risk state with
the Codex/Claude instances. See `docs/ab_comparison.md`.
