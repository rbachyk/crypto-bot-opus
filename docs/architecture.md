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
  exchange/              # exchange adapters
    base.py              # PublicMarketDataClient ABC
    bybit/               # Bybit adapters (package)
      public.py          # BybitPublicMarketData (public /v5/market/kline) — Phase 3
      signing.py / rest.py   # v5 HMAC signing + signed transport — Phase 8
      demo.py            # BybitDemoExecutionClient (DEMO only) — Phase 8
      mapper.py / errors.py  # responses→domain + explicit errors
  data/                  # market-data services (Phase 3)
    repository.py        # MarketKlineRepository (deterministic upsert de-dup)
    quality.py           # gaps, duplicates, staleness, assess_quality
    replay.py            # MarketDataReplayer (deterministic replay)
    downloader.py        # HistoricalKlineDownloader (paginated, idempotent)
  strategies/            # deterministic strategy interface (Phase 4)
    base.py              # Strategy ABC, Signal (+reason codes/features), no_trade()
    baseline.py          # MovingAverageTrendPullback (validation baseline)
    volatility_breakout.py   # VolatilityExpansionBreakoutStrategy (Phase 12, live-disabled)
    trend_continuation.py    # RegimeTrendContinuationStrategy (Phase 13, live-disabled)
    mean_reversion.py    # RangeMeanReversionVWAPStrategy (Phase 15 challenger, live-disabled)
    registry.py          # StrategyEntry/Registry + ValidationStatus (Phase 14)
    router.py            # StrategyRouter — inspectable, deterministic selection (Phase 14)
  backtest/              # backtest framework (Phase 4)
    engine.py            # BacktestEngine (next-bar fills, conservative ambiguity)
    costs.py             # ConservativeCostModel (adverse-only fees/spread/slippage)
    models.py            # BacktestConfig, BacktestTrade, ExitReason
    sources.py           # candle sources: repository + JSON fixture fallback
  analytics/             # performance metrics (Phase 4)
    metrics.py           # after-cost metrics, equity curve, drawdown
  risk/                  # deterministic risk engine — final authority (Phase 5)
  execution/             # paper/shadow (Phase 6) + DEMO execution (Phase 8)
    broker.py            # SimulatedBroker (adverse fills, single position, ambiguity→stop)
    recorder.py          # OperationalRecorder (records + instance/prefix isolation)
    runner.py            # TradingRunner (strategy → risk → simulated execution)
    demo_broker.py       # DemoBroker (risk-approved intent → Bybit demo order)
    reconciliation.py    # internal vs exchange orders/positions
    state.py             # ExecState order lifecycle state machine
    session.py / cli.py  # wire-up + shared CLI for the runners
  dashboard/             # authenticated read API + minimal UI (Phase 7)
    app.py               # FastAPI app factory (all routes)
    auth.py              # HTTP Basic (bcrypt/plaintext, constant-time)
    service.py           # status + filtered listings + control-state ops
    performance.py       # summary/equity/drawdown from ClosedTrade rows
    templates/index.html # minimal dashboard page
  ml/                    # controlled OFFLINE ml trade-quality filter (Phase 16)
    dataset.py           # build_candidates (one row/candidate), features, labels, versions
    split.py             # chronological 60/20/20 split (never shuffled)
    model.py             # TradeQualityModel ABC + baseline + pure-Python logistic regression
    evaluation.py        # per-split metrics + test breakdowns (classification + economics)
    registry.py          # ModelStatus/ModelEntry/ModelRegistry (none demo/live by default)
    filter.py            # MLTradeQualityFilter — approve/reject only, safe fallback
  portfolio/             # multi-pair foundation (Phase 17)
    symbol_config.py     # SymbolConfig/SymbolRegistry (only ETHUSDT enabled by default)
    agent.py             # PairAgent — one agent per symbol, proposals only (no execution)
    risk_manager.py      # PortfolioRiskManager — centralized FINAL authority + caps
  db/                    # persistence (Phase 2) incl. market_klines, bot_control_state
scripts/
  download_history.py    # fetch + store public klines (needs DATABASE_URL)
  validate_market_data.py # report duplicates/gaps/staleness for stored klines
  run_backtest.py        # run baseline backtest over stored/fixture candles
  run_paper.py           # run the PAPER loop (simulated orders/fills/positions)
  run_shadow.py          # run the SHADOW loop (theoretical intents + decisions)
  run_dashboard.py       # serve the dashboard/API on 127.0.0.1:<DASHBOARD_PORT>
  train_ml_filter.py     # OFFLINE: build → split → train → evaluate the ML filter
  run_gate_a.py          # OFFLINE: backtest+OOS every strategy, evaluate+store Gate A
```

The backtester also ships `backtest/gate_a.py` — a pure, deterministic Gate A evaluator
(sufficient OOS trades + positive OOS net/expectancy-R + profit factor + drawdown limit).
`scripts/run_gate_a.py` runs it for every strategy over a historical window — candles from
the DB/download **or** from local OHLCV CSV files (`--csv-file`; `.csv`/`.csv.gz`, header
sniffed, epoch s/ms/µs or ISO timestamps, multi-file concat + dedupe; `--no-store` for a
DB-free run) — and persists `gate_a_reports` rows; the dashboard shows the latest run
read-only at `GET /gate-a`. A stored pass is **evidence only** and never enables a strategy
for paper/demo/live.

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

### Execution-aware measurement (Phase 10)

Phase 10 sharpened the backtester's **measurement quality** (no new strategies):

- **Explicit, configurable costs** (`backtest/costs.py`): `from_bps(...)` for
  maker/taker fee, spread, slippage, and a **funding** estimate (bps per 8h).
  Funding is conservatively pro-rated over holding time and is **always a cost**.
  `net_pnl = gross − fees − spread − slippage − funding`; `R = net_pnl /
  initial_risk` (or `None` if risk-at-stop is invalid).
- **Config versioning** (`backtest/versioning.py`): a deterministic `config_version`
  over strategy (name + version + `params()`) + cost model + config is recorded on
  every trade and the result, so runs are attributable and tested configs trackable.
- **Out-of-sample foundation** (`backtest/walkforward.py`): **chronological** train/
  test split, expanding walk-forward windows, and an in-sample vs out-of-sample
  report. Time series are **never** shuffled.
- **Parameter sensitivity** (`backtest/sensitivity.py`): a small parameter grid →
  one after-cost row per config; a dispersion summary flags fragile/parameter-
  dependent "edge". It is a diagnostic, **not** an optimizer.
- **Breakdowns** (`analytics/breakdowns.py`): performance by side / strategy /
  strategy-version / session(hour) / regime. `by_regime` is populated as of Phase 11.

### Market regime detection (`features/regime.py`) — Phase 11

A rule-based `RegimeDetector` that **classifies and explains only** — it never places
orders and never overrides the deterministic risk engine. From OHLCV it computes
analytical features (returns, realized vol, ATR/ATR%, range ratio, SMA trend strength,
EMA slope, body/wick ratio, volume z-score) and a priority-ordered threshold classifier
returns one of nine `MarketRegime` values (five tradeable, four non-tradeable). It is
**deterministic + no-look-ahead** (classification depends only on the slice passed in;
warmup/empty → safe `no_trade`). The backtest engine and paper/shadow runner optionally
take a detector and tag the regime at the **decision bar** onto decisions and closed
trades (migration `0004`). The dashboard exposes `GET /regime` (current snapshot) and
`GET /performance/by-regime`. A regime-gated strategy *router* is deferred to Phase 14.

### VolatilityExpansionBreakoutStrategy (`strategies/volatility_breakout.py`) — Phase 12

The first serious algorithmic candidate, **disabled for demo/live by default**
(`enabled_for_live=False`). It follows the flow **market data → regime detector →
strategy proposal → risk engine → execution**: the strategy classifies regime itself
(Phase 11 detector, same slice) for eligibility, then applies ordered, explainable gates
(compression → close-break → expansion → directional confirmation → volatility-scaled
stop/target → spread & cost-buffer filter). It *proposes* only — every outcome (entry or
no-trade) carries reason codes + a feature snapshot, and the deterministic risk engine
remains the final authority. Deterministic, no-look-ahead, execution-aware (rejects when
the expected move doesn't clear ~2× round-trip cost). See `docs/strategy_contract.md`.

### RegimeTrendContinuationStrategy (`strategies/trend_continuation.py`) — Phase 13

The second serious candidate, **disabled for demo/live by default**. Same flow and
contract as Phase 12 (regime detector → proposal → risk engine → execution) with a
**strict regime-derived side**: `trend_up` → long only, `trend_down` → short only; all
other regimes blocked. Ordered, explainable gates: trend confirmation → realized-vol
instability → ATR-normalized pullback depth (the *retracement* of the leg, measured and
normalized **excluding the current bar**) → continuation trigger → exhaustion → structural
stop/target → spread & cost-buffer filter. Deterministic, no-look-ahead, propose-only;
the risk engine remains the final authority. See `docs/strategy_contract.md`.

### RangeMeanReversionVWAPStrategy (`strategies/mean_reversion.py`) — Phase 15

The third candidate (first countertrend), a **disabled-by-default challenger** that
trades **only** in the `range` regime. Same flow/contract as Phases 12/13 (regime
detector → router → proposal → risk engine → execution): range regime → stretch from a
rolling VWAP/mean → failed-continuation rejection (poke to a new extreme that closes back
with a wick — never just a band touch) → hard stop beyond the extreme + VWAP target →
spread/cost filter. **No averaging down, martingale, or grid** (constitutional, stateless,
single proposal — test-enforced). Registered `backtest_only` / `is_challenger` so the
router keeps it out of demo/live. See `docs/strategy_contract.md`.

### Strategy registry & router (`strategies/registry.py`, `router.py`) — Phase 14

The registry holds per-strategy metadata (version, `config_version`, `enabled`,
`enabled_for_live`, `validation_status`, allowed/blocked regimes, allowed trading modes,
symbols, priority, champion/challenger flags). The router takes the current regime,
symbol, and trading mode and returns a structured, **explainable** `RouterDecision`:
candidate / eligible / rejected strategies (each rejection with a reason code), the
chosen strategy + version/config/validation, or a `no_trade_reason`. It **selects
only** — deterministic, offline-testable, importing no exchange/execution module — so
the flow is `regime → registry → router → strategy proposal → risk engine → execution`
with risk as the final authority. Conservative gating makes demo/live require an
explicit `approved_*` status **and** the strategy's `enabled_for_live` flag, so
backtest-only candidates are never selected outside backtest. Read-only `GET /strategies`
and `GET /router` expose this on the dashboard; router-decision DB persistence is
**planned**.

### Controlled ML trade-quality filter (`ml/`) — Phase 16

ML here is a **filter**, not a strategy. The intended flow is `router → strategy
candidate → ML filter → risk engine (final authority) → execution`: the filter only
**approves/rejects** an existing candidate and **cannot** generate trades, size positions,
move stops, touch risk limits, bypass the router/risk engine, or contact an exchange
(test-enforced — `ml/filter.py` imports no exchange/execution/risk module). Training is
**offline only** (deterministic, pure-Python; no `partial_fit`/online path): a candidate
dataset is built from the conservative backtester (decision-time features paired with
realized, ambiguity-safe labels), split chronologically 60/20/20, trained, and evaluated
(classification + trade-economics). A model registry tracks status/versions; the default
status `candidate` permits **backtest only**, and **no model is approved for demo/live**.
Read-only `GET /models` exposes registry metadata; ML-decision persistence and runner
wiring are **planned**. See `docs/learning_pipeline.md`.

### Multi-pair architecture (`portfolio/`) — Phase 17

The foundation for safely supporting multiple symbols later. The flow is `market data per
symbol → PairAgent (regime → router → strategy candidate → optional ML) → centralized
PortfolioRiskManager → execution`. A **`PairAgent`** owns one symbol's state and produces
**candidate proposals only** — it has no broker/exchange path and cannot execute. The
**`PortfolioRiskManager`** is the **final authority**: it wraps the deterministic per-trade
risk engine (still the sizing authority) and adds the outer portfolio gates — emergency
stop / global pause, per-symbol disabled/kill/pause/mode, per-symbol & total position caps,
and per-symbol / total / correlated risk-at-stop caps — so it can veto an engine-approved
trade and never approves an engine-rejected one. `SymbolConfig`/`SymbolRegistry` carry
per-symbol policy; **only ETHUSDT is enabled by default**, additional symbols are disabled,
and no symbol allows `live_mainnet`. Read-only `GET /symbols`, `GET /portfolio`, and
`GET /performance/by-symbol` expose multi-pair state. Live multi-pair loop wiring,
persisted portfolio open-risk, and authenticated symbol controls are **planned**. See
`docs/safety.md`.

### Paper & shadow trading (`execution/`, `risk/`) — Phases 5–6

**Simulated only — no real exchange orders, no private API, no credentials.** The
runner threads each bar through the deterministic risk engine, which has **final
authority**:

```
candles ─▶ Strategy.evaluate ─▶ Signal ─▶ TradeProposal
                                              │
                              MarketConditions ▼ (emergency/pause/stale/spread)
                                        RiskEngine.evaluate  ── FINAL AUTHORITY
                                       /            \
                              rejected              approved (sized: risk-at-stop)
                                 │                      │
                   record RiskDecision           OrderIntent (CBOT_OPUS-...)
                   (+ reason code, audit)        /                 \
                                          PAPER                    SHADOW
                                    Order(filled)+Fill+        Order(status=intent)
                                    Position; on exit          only; theoretical
                                    ClosedTrade + equity       ClosedTrade record
```

* **Paper** simulates internal orders, fills, positions, and closed trades; **shadow**
  records only theoretical order *intents* and decisions (plus a theoretical closed
  trade) — no fills, no positions.
* Fills are conservative/adverse; intrabar stop+target both touched → **stop**
  (worst case). Non-lookahead: signals fill at the next bar's open.
* Every record carries `bot_instance_id=opus`; client-order-IDs use `CBOT_OPUS`;
  foreign prefixes (`CBOT_CODEX`/`CBOT_CLAUDE`) are refused.
* Deterministic on replayed/fixture data. Bybit **demo** execution is Phase 8.

### Bybit demo execution (`exchange/bybit/`, `execution/`) — Phase 8

**Demo/test execution only — never mainnet.** Same flow, real demo orders:

```
strategy → risk approval → OrderIntent (CBOT_OPUS-…)
                               │
                          DemoBroker.place_intent()  ── ownership + idempotency + emergency-stop
                               │   persist Order(submitted)
                               ▼
            BybitDemoExecutionClient → BybitRestClient (HMAC-signed) → api-demo.bybit.com
                               │   map response → ExecState; persist; audit
                               ▼
                     Reconciler: internal vs exchange orders/positions
```

* The demo client **refuses a mainnet environment**, uses demo credentials + the
  demo base URL only, and never sends the secret in a body/log. Errors surface as
  explicit `BybitAPIError` / `BybitTransportError` (never swallowed).
* **Ownership:** only `CBOT_OPUS`-prefixed orders are placed/cancelled/flattened;
  foreign-prefix orders are refused (cancel/flatten) or flagged (reconcile).
* **Idempotency:** the client-order-ID (Bybit `orderLinkId`) is the key — duplicates
  are not re-placed. Emergency stop blocks new orders.
* **Account-level positions:** Bybit positions are per-symbol/account and cannot be
  attributed to a client-order-ID prefix — clean A/B/C needs separate demo accounts.

### Dashboard & read API (`dashboard/`) — Phase 7

A **read-mostly** FastAPI app over the persisted operational records — no exchange
orders, no Bybit private API. HTTP Basic auth (bcrypt hash preferred) guards every
route except `/health`; `/config` exposes only `safe_public_config()` (no secrets).
Performance analytics (`performance.py`) compute Decimal-exact profit factor /
expectancy / RR / equity / drawdown from `ClosedTrade`, reusing `analytics.metrics`.
Operational controls (`POST /bot/*`) flip **persisted** flags in `bot_control_state`
(one row per instance) and audit the action — a trading loop consults them; the
dashboard itself never trades. Served on `127.0.0.1` only; Caddy reverse-proxies
`crypto-bot-opus.datonum.com`. See [`dashboard_spec.md`](dashboard_spec.md).

## Trading modes

`backtest` (historical only), `paper` (internal simulation), `shadow` (intents
only, never placed), `bybit_demo` (demo orders only), `live_mainnet` (real orders,
disabled by default, fully gated). See `docs/safety.md`.

## Runtime topology (Phase 9 — Docker Compose)

`docker-compose.yml` (project `crypto_bot_opus`) runs: `postgres` (persistent
`pgdata` volume, not published), one-shot `migrate` (`alembic upgrade head`), and
`dashboard` (the FastAPI app serving **API + UI**, published on `127.0.0.1:8503`
only). Caddy terminates TLS and reverse-proxies the public hostname to that
localhost port.

```
                      Cloudflare DNS  (user-managed)
                              │  crypto-bot-opus.datonum.com  (A → VPS)
                              ▼
                       Caddy (TLS + Basic Auth)
                              │  reverse proxy → 127.0.0.1:8503
                              ▼
        dashboard  (FastAPI: API + UI; app-level auth)   ← 127.0.0.1 only
                              │
                              ▼
                  Risk engine (final authority)
              ┌───────────────┼───────────────────┐
              ▼               ▼                     ▼
        Market data      Persistence         Exchange adapter
        (public)         (PostgreSQL, vol)   (Bybit DEMO; mainnet disabled)
```

Raw Docker ports are **never** published to `0.0.0.0`; only `80`/`443` (Caddy) face
the internet. `API_PORT=8003` is reserved for a future separate API service (also
localhost-only when added). See `docs/deployment_vps.md` and
`docs/vps_caddy_cloudflare.md`.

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
