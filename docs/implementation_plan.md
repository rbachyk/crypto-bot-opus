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
| 6 | Paper & shadow trading (no real exchange orders) | ✅ Done |
| 7 | Authenticated dashboard v1, analytics, equity curve, protected controls | ✅ Done |
| 8 | Bybit **demo** execution, order lifecycle, reconciliation, flatten | ✅ Done |
| 9 | VPS deployment, Docker Compose, Caddy/Cloudflare, localhost-only ports | ✅ Done |
| 10 | Execution-aware backtesting: bps costs+funding, OOS split, sensitivity, breakdowns | ✅ Done |
| 11 | Market regime detection v1 (rule-based, deterministic, no-look-ahead) | ✅ Done |
| 12 | VolatilityExpansionBreakoutStrategy v1 (disabled for demo/live by default) | ✅ Done |
| 13 | RegimeTrendContinuationStrategy v1 (disabled for demo/live by default) | ✅ Done |
| 14 | Strategy registry + inspectable regime/mode/validation-gated router | ✅ Done |
| 15 | RangeMeanReversionVWAPStrategy v1 (disabled-by-default range-only challenger) | ✅ Done |
| 16 | Controlled ML trade-quality filter (offline; no model demo/live-approved) | ✅ Done |
| 17 | Multi-pair architecture foundation (per-pair agents + centralized portfolio risk) | ✅ Done |
| 18+ | Mainnet preparation, minimal mainnet, production hardening | ⬜ Planned |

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

## What Phase 6 delivered

- `src/crypto_trading_bot/execution/` — paper & shadow trading (**simulated only**):
  - `broker.py` — `SimulatedBroker`: conservative adverse fills, single-position
    lifecycle, intrabar stop/target ambiguity → stop, after-cost economics.
  - `recorder.py` — `OperationalRecorder`: persists strategy/risk decisions, orders,
    fills, positions, closed trades, account snapshots, and audit events; enforces
    `bot_instance_id=opus` and refuses foreign-prefix client-order-IDs.
  - `runner.py` — `TradingRunner`: drives strategy → **risk engine (final
    authority)** → simulated execution; non-lookahead (next-bar-open fills);
    records accepted / rejected (with reason) / no-trade decisions; audits run
    start/stop and emergency-stop/pause blocks.
  - `session.py` / `cli.py` — wire-up + shared CLI for the two runners.
- `scripts/run_paper.py`, `scripts/run_shadow.py`.
- Tests (`tests/execution/`, `tests/test_phase6_safety_regression.py`): paper
  lifecycle (decisions/orders/fills/positions/trades/P&L), shadow intents (no
  fills/positions), emergency-stop/pause/stale blocking, risk-rejection prevents
  orders, `bot_instance_id=opus` on every record, `CBOT_OPUS` client IDs,
  foreign-prefix refusal, determinism on fixtures, plus the Phase 0–5 regression.

> **Phase 6 places no real exchange orders.** Paper = simulated internal
> execution; shadow = theoretical order intents + decision tracking. Neither proves
> live profitability. No Bybit private API, no credentials. Bybit **demo** execution
> begins only in Phase 8. The risk engine remains final authority; mainnet stays
> disabled.

## What Phase 7 delivered

- `src/crypto_trading_bot/dashboard/` — FastAPI app (`create_app`) over the
  persisted records:
  - `auth.py` — HTTP Basic (bcrypt hash preferred, plaintext fallback); all routes
    except `/health` require auth when enabled.
  - `service.py` — `/status` assembly, filtered listings, generic ORM→JSON
    serialization (Decimal→string), and control-state operations.
  - `performance.py` — Decimal-exact summary / equity-curve / drawdown from
    `ClosedTrade` (reuses `analytics.metrics`).
  - `app.py` — all routes (`/health`, `/status`, `/config`, `/positions`, `/orders`,
    `/fills`, `/trades`+filters, `/signals`, `/decisions`, `/performance/*`,
    `/logs/recent`, `/audit`, `POST /bot/{pause,resume,emergency-stop,
    clear-emergency-stop,flatten}`), plus a minimal HTML dashboard at `/`.
- Persistence: `bot_control_state` table (`BotControlState` + repository) for
  durable pause/emergency flags; migration `0003_bot_control_state` (no drift).
- Settings: added `EXCHANGE` / `DEFAULT_SYMBOL` / `SYMBOLS` (+ safe-config), and a
  `version` attribute on `Strategy` (status display).
- `scripts/run_dashboard.py` (binds `127.0.0.1` only).
- Tests (`tests/dashboard/`, `tests/test_phase7_safety_regression.py`): auth on
  every protected route, secret hygiene on `/config`, status fields, performance
  metrics (profit factor/expectancy/RR/net/drawdown), equity/drawdown curves,
  trade date+attribute filters, controls mutate state + audit under `opus`, plus
  the Phase 0–6 regression.

> **Phase 7 places no real orders and uses no Bybit private API.** It is
> read-mostly; control routes only flip persisted flags + audit (the `flatten`
> control records a request — execution lands in Phase 8). Secrets are never
> exposed; mainnet remains disabled.

## What Phase 8 delivered

- `src/crypto_trading_bot/exchange/bybit/` (the former `bybit.py` is now a package):
  - `signing.py` — Bybit v5 HMAC-SHA256.
  - `rest.py` — authenticated signed GET/POST transport (injectable `httpx`;
    explicit `BybitAPIError`/`BybitTransportError`; no secrets logged).
  - `demo.py` — `BybitDemoExecutionClient`: place/cancel/query orders, fills,
    positions, wallet. Refuses a mainnet environment; refuses foreign-prefix
    cancels; uses demo credentials + demo base URL only.
  - `mapper.py` — responses → `ExchangeOrder`/`ExchangePosition`/`ExchangeFill`
    and Bybit status → `ExecState`. `errors.py`, `public.py` (Phase 3 adapter).
- `src/crypto_trading_bot/execution/`:
  - `state.py` — order lifecycle state machine (`ExecState` + transitions).
  - `demo_broker.py` — `DemoBroker`: risk-approved intent → demo order, with
    persistence, **ownership**, **idempotency** (client-order-ID), **emergency-stop**
    blocking, exchange-error → `failed`, cancel, and emergency `flatten`
    (Opus-owned only).
  - `reconciliation.py` — compare internal vs exchange orders/positions; flags
    `foreign_prefix`, `unknown_exchange_order`, `missing_on_exchange`,
    partial/filled/cancelled, and position mismatches.
- Settings: `BYBIT_DEMO_API_KEY`/`_SECRET`, `BYBIT_DEMO_BASE_URL`,
  `BYBIT_RECV_WINDOW_MS`; `has_demo_credentials` in safe config (never the values);
  `ExecState` added to `domain.enums`.
- Tests (`tests/exchange/`, `tests/execution/`, `tests/test_phase8_safety_regression.py`):
  signing, mapping, signed-request construction, error handling, ownership refusal,
  broker place/idempotency/emergency/failure/cancel/flatten, reconciliation state
  transitions, and demo/mainnet separation + secret hygiene.

> **Phase 8 is DEMO/test execution only.** No mainnet. Demo credentials are
> separate from mainnet keys and never exposed. Only `CBOT_OPUS`-owned orders are
> managed; foreign prefixes are refused/flagged. Mainnet stays disabled by default.
> **Account-level position limitation:** Bybit positions are account-level per
> symbol — clean A/B/C comparison requires separate demo accounts/subaccounts.

## What Phase 9 delivered

- `Dockerfile` (non-root, ships templates), `.dockerignore`, and
  `docker-compose.yml` (project `crypto_bot_opus`): `postgres` (persistent `pgdata`
  volume + `pg_isready` healthcheck, **not published**), one-shot `migrate`
  (`alembic upgrade head`), and `dashboard` (FastAPI API+UI) published on
  **`127.0.0.1:8503` only** with a `/health` healthcheck and `restart: unless-stopped`.
- `.env.opus.example` deployment template (placeholders only; `.env.opus`
  git-ignored), `Makefile` convenience targets, and `scripts/backup_db.sh` /
  `scripts/restore_db.sh`.
- Docs: `deployment_vps.md` (build/migrate/run/health/logs/restart/backup/verify),
  `vps_caddy_cloudflare.md` (Cloudflare DNS, Caddy reverse-proxy + env-var Basic
  Auth, safe reload, firewall, troubleshooting), `incident_response.md` (runbook).
- Tests (`tests/deploy/`): compose binds ports `127.0.0.1`-only, Postgres
  unpublished, volume/healthcheck/restart present, non-root image, env templates are
  placeholders-only, demo deployment requires dashboard auth, mainnet stays disabled.

> **Phase 9 is deployment/operational safety only.** No mainnet, no new strategies,
> no ML. Raw Docker ports are never exposed publicly; the dashboard is reachable
> only via Caddy → `127.0.0.1:8503`. Secrets stay in git-ignored env files.

## What Phase 10 delivered

Execution-aware **measurement quality** improvements to the existing backtester
(no new strategies):

- `backtest/costs.py` — explicit, configurable costs: `from_bps(...)` (maker/taker
  fee bps, spread bps, slippage bps, funding bps/8h), maker-vs-taker `fee(...)`,
  and a conservative pro-rated `funding_cost(...)`. Funding is **always a cost**.
- `BacktestTrade` now records `funding`, `strategy_name`, `strategy_version`,
  `config_version`, and a `regime` placeholder; `net_pnl` is after fees + spread +
  slippage + funding; `r_multiple = net_pnl / initial_risk` (or `None` if invalid).
  `PerformanceMetrics` adds `total_funding`. Intrabar stop+target is still resolved
  to the **stop** (never target-first), flagged `ambiguous`.
- `backtest/versioning.py` — deterministic `config_version` over strategy (name +
  version + `params()`), cost model, and config; `Strategy.params()` added.
- `backtest/walkforward.py` — **chronological** `chronological_split`,
  `walk_forward_windows` (expanding), and `out_of_sample_report` (in-sample vs
  out-of-sample). No random shuffling.
- `backtest/sensitivity.py` — `param_grid` + `parameter_sensitivity` (one after-cost
  row per config, with `config_version`) + `summarize_sensitivity` (dispersion /
  overfitting signal — not an optimizer).
- `analytics/breakdowns.py` — performance `by_side` / `by_strategy` /
  `by_strategy_version` / `by_session` (hour-of-day); `by_regime` supported but
  unpopulated until **Phase 11**.
- `scripts/run_backtest.py` — `--taker-fee-bps`/`--maker-fee-bps`/`--spread-bps`/
  `--slippage-bps`/`--funding-bps-8h`, `--oos-split`, and a side/strategy breakdown
  in the output.

> **Phase 10 is measurement quality, not signal generation.** No new strategies, no
> regime detection (Phase 11), no ML, no mainnet. Net P&L is **after** all estimated
> costs; positive backtests still do **not** prove live profitability.

## What Phase 11 delivered

A **rule-based market regime detector** that *classifies and explains only* — it never
places orders and never overrides the deterministic risk engine:

- `features/regime.py` — `RegimeDetector` computes analytical features (1/5/15/60-bar
  returns, realized vol, ATR/ATR%, range ratio, SMA trend strength, EMA slope,
  body/wick ratio, volume z-score, recent mean volume) from OHLCV only, then a
  priority-ordered, threshold classifier returns one of nine regimes:
  `trend_up`, `trend_down`, `range`, `volatility_expansion`, `volatility_compression`
  (tradeable) and `high_volatility_chop_no_trade`, `low_liquidity_no_trade`,
  `abnormal_market_no_trade`, `no_trade` (non-tradeable). `MarketRegime.is_tradeable`
  expresses the gate.
- **Deterministic + no-look-ahead**: a classification uses only the candle slice passed
  to it; appending future candles never changes a past label (test-enforced). Empty /
  warmup history fails safe to a non-tradeable `no_trade` with an `insufficient_data`
  reason. Features are analytical floats (documented); money stays Decimal.
- `RegimeSnapshot` carries `regime`, `is_tradeable`, `reason_codes`, and the full
  `features` dict for inspection. Thresholds are explicit, round, documented defaults —
  **not** tuned on a sample.
- **Integration**: the backtest engine and the paper/shadow `TradingRunner` accept an
  optional `regime_detector` and tag the regime at the **decision bar** onto strategy
  decisions and closed trades (migration `0004` adds nullable `regime` columns to
  `strategy_signals`, `strategy_decisions`, `closed_trades`). With no detector the
  columns stay `NULL`. The Phase 10 `by_regime` breakdown is now populated.
- **Dashboard** (read-only, auth'd): `GET /regime` returns the current `RegimeSnapshot`
  classified from the most recent stored klines; `GET /performance/by-regime` groups
  closed-trade performance by entry regime; `/status` now reports `current_regime` +
  `regime_snapshot`.

> **Phase 11 is classification, not a new strategy.** No `VolatilityExpansionBreakout`
> or any new strategy, no ML, no mainnet, no weakened safety gates. Planned features
> needing data beyond OHLCV (spread bps, VWAP distance, funding proximity,
> order-book/liquidity depth) are **(planned)**; liquidity currently uses a volume floor.

## What Phase 12 delivered

`VolatilityExpansionBreakoutStrategy` v1 — the first serious algorithmic candidate
(`strategies/volatility_breakout.py`), **disabled for demo/live by default**
(`enabled_for_live=False`):

- **Concept:** compression → expansion → directional confirmation → execution/cost
  filter → propose. Not a naive high/low break. Deterministic, no-look-ahead,
  warmup ≈ 43 bars.
- **Regime-aware:** classifies regime itself (Phase 11 detector, same history slice)
  and only proposes in `volatility_expansion` / `trend_up` (long) / `trend_down`
  (short); blocked in `range`, `volatility_compression`, and all no-trade regimes.
- **Explainable:** ordered gates each with a reason code (`no_compression`,
  `no_breakout`, `blocked_regime`, `insufficient_volatility_expansion`,
  `weak_directional_confirmation`, `stop_distance_invalid`, `spread_too_high`,
  `expected_move_too_small`, `cost_buffer_not_met`, …); a no-trade is an **explicit**
  `flat` signal carrying reasons + a feature snapshot, never silent.
- **Execution-aware:** rejects when the expected move doesn't clear ~2× the round-trip
  cost (fee + spread + slippage), when spread is too high, or when the stop distance is
  out of bounds. Volatility-scaled stop/target (`risk = ATR`, planned RR = 2.0).
- **Contract:** extends `Signal` with optional `reason_codes` / `features` / `regime` /
  `expected_move` / `planned_rr` (backward-compatible); adds `Strategy.config_hash()`
  and `Strategy.enabled_for_live`. Integrated into the backtester
  (`run_backtest.py --strategy vol_breakout`) with regime/side breakdowns, costs,
  ambiguity count, and `config_version`.

> **Phase 12 proves the *plumbing* for an execution-aware strategy — not edge.** The
> strategy is disabled for demo/live; positive backtests do **not** prove live
> profitability. Single-timeframe input, conservative config-based costs, and a
> same-series HTF-slope proxy are documented limitations (true HTF data, live spread,
> order-book/liquidity, funding estimate are **planned**).

## What Phase 13 delivered

`RegimeTrendContinuationStrategy` v1 — the second serious candidate
(`strategies/trend_continuation.py`), **disabled for demo/live by default**
(`enabled_for_live=False`):

- **Concept:** confirmed trend regime → statistically valid pullback → continuation
  trigger → execution/cost filter → propose. Not a discretionary EMA-pullback.
  Deterministic, no-look-ahead, warmup ≈ 42 bars.
- **Strict regime-derived side:** the candidate side comes *from the regime* —
  `trend_up` → long only, `trend_down` → short only — so a long is never produced in a
  downtrend and a short never in an uptrend (test-enforced). All other regimes blocked;
  `high_volatility_chop_no_trade` reports the dedicated `high_volatility_chop` reason.
- **Measurable pullback:** retracement of the trend leg, ATR-normalized and measured
  **excluding the current bar** (and using an ATR that excludes the current bar), so a
  clean trend reads as *too-shallow*, not deep, and the trigger bar's size can't change
  the pullback's validity. Bounds: 0.5–1.5 ATR.
- **Explainable:** ordered gates each with a reason code (`blocked_regime`,
  `wrong_side_for_regime`, `trend_not_confirmed`, `pullback_too_shallow`,
  `pullback_too_deep`, `continuation_not_confirmed`, `trend_exhaustion_detected`,
  `high_volatility_chop`, `stop_distance_invalid`, `spread_too_high`,
  `expected_move_too_small`, `cost_buffer_not_met`, `missing_required_data`, …); a
  no-trade is an **explicit** `flat` signal with reasons + a feature snapshot.
- **Execution-aware:** structural stop beyond the pullback swing extreme, planned RR
  1.5, with the same spread/expected-move/cost-buffer filter as Phase 12. Integrated
  into the backtester (`run_backtest.py --strategy trend_continuation`) with
  regime/side breakdowns, costs, ambiguity count, and `config_version`. Reuses the
  Phase 12 `Signal` metadata + `config_hash()` + `enabled_for_live` contract (no
  further `Signal`/schema changes).

> **Phase 13 is a second candidate's plumbing — not edge.** Disabled for demo/live;
> positive backtests do **not** prove live profitability. Single-timeframe input,
> same-series slope proxies, config-based costs, and no VWAP/order-book inputs are
> documented limitations (**planned**).

## What Phase 14 delivered

A **strategy registry** and an **inspectable, deterministic router** that make strategy
selection controlled, explainable, regime-aware, and validation-aware — without
weakening any safety control:

- `strategies/registry.py` — `StrategyEntry` metadata (version, `config_version`,
  `enabled`, `enabled_for_live`, `validation_status`, allowed/blocked regimes, allowed
  trading modes, symbols, `priority`, `is_champion`/`is_challenger`,
  `disabled_reason`/`promotion_blocked_reason`, notes, `created_at`); a
  `ValidationStatus` enum (`planned … approved_for_mainnet … disabled/rejected`); a
  conservative status→modes policy (`modes_for_status`); `StrategyRegistry`; and
  `build_default_registry()` (the baseline + the two Phase 12/13 candidates, all
  **backtest-only**).
- `strategies/router.py` — `StrategyRouter.select(...)` returns a structured
  `RouterDecision` (timestamp, `bot_instance_id`, symbol, trading mode, regime,
  candidate/eligible/rejected strategies with per-strategy reason codes, chosen
  strategy + version/config/validation, or a `no_trade_reason`). **Selects only** — it
  imports no exchange/execution module (test-enforced) and never sizes risk or places
  orders.
- **Safety filtering (ordered, deterministic):** `disabled` → `symbol_not_supported` →
  `insufficient_regime_data` → `regime_no_trade` → `regime_not_allowed` →
  `mode_not_approved` → `not_enabled_for_live`. Demo/live require an explicit
  `approved_*` status **and** the strategy's own `enabled_for_live` flag, so the
  backtest-only candidates are never selectable in paper/shadow/demo/live. No-trade
  reasons: `no_strategies_registered`, `insufficient_regime_data`, `no_trade_regime`,
  `no_eligible_strategy`.
- **Dashboard (read-only, auth'd):** `GET /strategies` (registry metadata) and
  `GET /router` (current decision for the instance's symbol + trading mode, regime from
  the latest klines).
- **Champion/challenger foundation:** `is_champion` / `is_challenger` /
  `validation_status` / `promotion_blocked_reason` metadata; the two candidates are
  registered as challengers blocked from promotion pending Gate A.

> **Phase 14 is controlled *selection*, not edge and not new trading.** The router does
> not change the existing runner (still single-strategy); it adds the selection layer +
> visibility. It never bypasses the risk engine and cannot enable a strategy for
> demo/live that its status/flag don't already permit. Router-decision **DB persistence**
> is **(planned)** — decisions are computed on demand / structured-loggable today.

## What Phase 15 delivered

`RangeMeanReversionVWAPStrategy` v1 — the third candidate and first *countertrend* one
(`strategies/mean_reversion.py`), a **disabled-by-default challenger**:

- **Concept:** range regime → price stretched from VWAP/mean → failed continuation
  (rejection) → bounded revert toward VWAP → execution/cost filter → propose.
  Deterministic, no-look-ahead, warmup ≈ 23 bars.
- **Strict range-only eligibility:** trades **only** in the `range` regime; blocked in
  `trend_up`/`trend_down` (`trend_regime_blocked`), `volatility_expansion`
  (`volatility_expansion_blocked`), and `volatility_compression` / all `*_no_trade` /
  `no_trade` (`blocked_regime`). A short is never produced because price is high in an
  uptrend, nor a long because price is low in a downtrend.
- **VWAP/mean deviation:** a rolling volume-weighted average (explicit rolling-mean
  fallback when volume is unavailable, flagged `vwap_available`); the *stretch* is
  measured at the rejection **extreme** (low for long / high for short), ATR-normalized
  with an ATR that excludes the current bar.
- **Failed-continuation rejection (never a band touch):** a poke to a new recent extreme
  that closes back in the upper/lower part of its own bar with a long rejection wick.
- **Hard prohibitions (constitutional — no code exists for them, test-enforced):** no
  averaging down, martingale, grid escalation, adding to losers, or recovery logic. The
  strategy is stateless and proposes a single bounded trade per setup.
- **Stop/target + costs:** hard stop beyond the rejection extreme, target at VWAP, with
  a planned-RR floor and the same spread/expected-move/cost-buffer filter as Phase 12/13.
  Reason codes: `trend_regime_blocked`, `volatility_expansion_blocked`, `blocked_regime`,
  `insufficient_warmup`, `missing_required_data`, `vwap_or_mean_unavailable`,
  `deviation_too_small`, `trend_strength_too_high`, `failed_reversal_not_confirmed`,
  `spread_too_high`, `expected_move_too_small`, `cost_buffer_not_met`,
  `stop_distance_invalid`, `risk_reward_invalid`.
- **Registry/router:** registered as a `backtest_only`, `is_challenger=True` entry
  (`allowed_regimes={"range"}`), so the router rejects it (`mode_not_approved`) in
  paper/shadow/demo/live. Backtestable via `run_backtest.py --strategy mean_reversion`.

> **Phase 15 is a disabled challenger's plumbing — not edge.** Not approved for
> demo/live, not a champion, never auto-promoted; positive backtests do **not** prove
> live profitability. Rolling-window VWAP (not session-anchored), config-based costs, and
> no band/order-book inputs are documented limitations (**planned**).

## What Phase 16 delivered

The first **controlled, offline ML trade-quality filter** (`ml/` package) — a *filter*,
never a strategy. Rule-based strategies generate candidates; an offline-trained model may
only **approve/reject** them. ML never generates signals, never bypasses the router or the
deterministic risk engine, never self-modifies during trading, and **no model is approved
for demo/live**.

- **Dataset** (`ml/dataset.py`): `build_candidates(...)` → one row per candidate trade
  (not per candle), realized with the **conservative** backtester (next-bar fills,
  stop-first ambiguity, after-cost R) and paired with the strategy's **decision-time**
  feature snapshot. Features are decision-time only (test-enforced no leakage); labels are
  the realized outcome. Binary `label` (target-before-stop; ambiguous → not a win) +
  regression `future_r`. Versioned `FEATURE_SET_VERSION` / `LABEL_DEF_VERSION` + a
  `dataset_hash`.
- **Split** (`ml/split.py`): chronological **60/20/20** — never shuffled; test is the most
  recent data, never tuned on.
- **Models** (`ml/model.py`): pure-Python, dependency-free, **offline-trained** —
  `BaselineHeuristicModel` (untrained default/fallback) and a deterministic
  `LogisticRegressionModel` (`fit()` offline only; no `partial_fit`/online path).
- **Evaluation** (`ml/evaluation.py`): per-split precision/recall/accuracy/FPR/FNR/ROC-AUC
  + confusion matrix, label distribution, avg future R accepted-vs-rejected, expectancy in
  R for accepted, net expectancy, and test breakdowns by strategy/regime/side.
- **Registry** (`ml/registry.py`): `ModelStatus` + a conservative status→modes policy
  (`candidate`/`challenger` = backtest only; demo/live need explicit `approved_*`),
  `ModelEntry` metadata (versions, dataset version, periods, metrics). `default_model_registry()`
  registers only the untrained baseline as a `candidate`.
- **Filter** (`ml/filter.py`): `MLTradeQualityFilter.evaluate(features)` → `FilterDecision`
  (approved, score, threshold, model name/version, feature-set version, reason codes,
  feature snapshot, `bot_instance_id`). **Safe fallback:** no model → **reject**
  (`model_unavailable`) unless an explicit research bypass in a research mode; never a
  silent approve. Returns a decision, not a trade; imports no exchange/execution/risk module.
- **Offline research:** `scripts/train_ml_filter.py` builds → splits → trains → reports.
- **Dashboard:** read-only `GET /models` (registry metadata; no training/promotion controls,
  none demo/live-approved).

> **Phase 16 is a controlled offline foundation — not edge and not live ML.** No model is
> demo/live-approved; ML cannot generate trades or bypass risk; the runner is unchanged
> (the filter is a callable layer + tests + docs). On synthetic fixtures the metrics are
> artifacts, not edge. Wiring the filter into the runner, persisted ML decisions, and
> richer models are **(planned)**.

## What Phase 17 delivered

The **multi-pair architecture foundation** (`portfolio/` package): one **pair agent per
symbol** producing candidates, under a **centralized portfolio risk manager** that is the
final authority on portfolio-level exposure. ETHUSDT remains the only enabled symbol; no
multi-pair demo/live is enabled by default.

- **Symbol config** (`portfolio/symbol_config.py`): `SymbolConfig` (enabled, allowed
  trading modes, exchange metadata, per-symbol risk caps, max open positions, allowed
  strategies, correlation group, pause/kill) + `SymbolRegistry`. `build_symbol_registry()`
  enables **only the default symbol (ETHUSDT)**; additional symbols are registered
  **disabled**, and **no symbol allows `live_mainnet`** by default.
- **PairAgent** (`portfolio/agent.py`): owns symbol-specific state (regime detector +
  symbol-aware router + latest regime/features) and turns market data into a **candidate
  proposal only** — it has **no broker/exchange/execute** path (test-enforced), routes
  candidates to portfolio risk, and optionally runs the Phase 16 ML filter (approve/reject
  only). A disabled symbol's agent produces no candidate.
- **PortfolioRiskManager** (`portfolio/risk_manager.py`): wraps the deterministic per-trade
  `RiskEngine` (still the **sizing** authority) and adds the **outermost** portfolio gates:
  emergency stop / global pause → symbol disabled / kill-switch / paused / mode-not-allowed
  → per-symbol & total position caps → per-symbol risk-at-stop cap, total risk-at-stop cap,
  and same-group same-direction **correlated-exposure** cap (`crypto_major`). It can veto an
  engine-approved trade and never approves an engine-rejected one. New reason codes:
  `global_pause`, `symbol_paused`, `symbol_kill_switch`, `symbol_mode_not_allowed`,
  `portfolio_risk_exceeded`, `symbol_risk_exceeded`, `max_symbol_positions`,
  `correlated_exposure_exceeded`.
- **Dashboard:** read-only `GET /symbols` (per-symbol config + status), `GET /portfolio`
  (counts + enabled symbols + emergency/pause), `GET /performance/by-symbol`.
- **Persistence:** operational records already carry `symbol` + `bot_instance_id` (no
  schema change); per-symbol performance groups by `symbol`.

> **Phase 17 is the architecture foundation — not multi-pair trading.** ETHUSDT stays the
> only enabled symbol; additional symbols are disabled; pair agents cannot execute;
> centralized portfolio risk is the final authority and conservatively caps total
> positions/risk (defaults: 1 position, tight risk + correlated caps). Wiring agents into a
> live multi-pair loop, persisted portfolio open-risk, authenticated symbol pause/enable
> controls, and live exchange metadata (tick/step/min-notional) are **(planned)**.

## Explicitly out of scope right now

Mainnet preparation / minimal mainnet (Phases 18–19) and production hardening (Phase 20),
plus live mainnet. These are **(planned)**.

## Working protocol (per task)

1. Read `CLAUDE.md`. 2. Inspect repo state. 3. Identify the phase. 4. Don't jump
ahead. 5. Plan a small slice. 6. Implement. 7. Add/update tests. 8. Run
tests/lint/types. 9. Update docs if behavior changed. 10. Summarize changes,
decisions, tests, failures, limitations, acceptance, and the next task.

## Recommended next task

**Phase 18 — Mainnet preparation**: a mainnet adapter behind all hard gates, a mainnet
runbook, dry-run verification, and smallest-size readiness — with **tests proving mainnet
stays blocked by default**, all gates required, no accidental activation possible, only a
validated champion strategy usable, a withdrawal-disabled API key documented, and hard
loss limits. No live orders; mainnet remains disabled. (Then Phases 19–20: minimal mainnet
and production hardening.)
