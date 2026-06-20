# AGENTS.md — crypto-trading-bot (Opus implementation)

This file is for any AI agent (or human) picking up work on this repository.

## Source of truth for rules and roadmap

**`CLAUDE.md` is authoritative** for: the product goal, the non-negotiable safety rules,
instance-isolation requirements, the Phase 0–20 roadmap, the strategy-validation gates (A–E),
and the working protocol. Read it first. Nothing in this file overrides it.

Key invariants (summary — see `CLAUDE.md` for the full list):

- Mainnet is disabled by default and requires every hard gate. Safe modes only:
  `backtest`, `paper`, `shadow`, `bybit_demo`.
- The deterministic risk engine is the **sole** entry authority. Strategy proposes, risk approves,
  execution executes. ML may only filter candidates; it can never place trades or bypass risk.
- No strategy is enabled for demo/live until it passes the validation gates. A good backtest is
  *evidence for a human review*, never an automatic enablement.
- Instance is `opus`: `ORDER_CLIENT_ID_PREFIX=CBOT_OPUS`, API `8003`, dashboard `8503`. Foreign
  prefixes (`CBOT_CODEX`, `CBOT_CLAUDE`) must be rejected. Never commit secrets.
- Package is `crypto_trading_bot` (not `_opus`). Use `Decimal` for all money/price/qty/PnL/risk.

## Conventions

- Python 3.11, `uv`, `ruff`, `mypy` (strict), `pytest`. Run `uv run ruff check`,
  `uv run mypy src`, and `uv run pytest` before committing.
- Commit directly to `main` (this is a solo research repo); end commit messages with
  `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>`.
- Postgres in prod (NUMERIC via a custom `DecimalType`), SQLite for tests. Migrations live in
  `migrations/versions/` — on deploy, **build and run the `migrate` image as well as `dashboard`**.
- There are unrelated `trading-bot-*` Docker containers on the host (a different project). Do not
  touch them. This project's compose stack is `crypto_bot_opus`.
- The dashboard is the control surface: experiments, backtests, carry runs, and the demo loop are
  all meant to be triggered as background jobs from the UI.

---

# Current Implementation State

> **Snapshot date: 2026-06-20.** This section is a 100%-honest inventory of what exists, what does
> not, and where the implementation deliberately diverges from the original `CLAUDE.md`
> specification. It is the part to update whenever the real state changes.

## Headline status (read this first)

- **The platform is built and tested; no profitable strategy has been found.** ~800 tests pass;
  ruff + mypy clean. The infrastructure through demo execution is complete.
- **Nothing is promoted to demo/live.** Every directional strategy/suite tested to date is
  **net-negative out-of-sample** after conservative costs (latest 12-suite run on full BTC/ETH/SOL
  history: **0/12 passed** the OOS gate, profit factor ~0.81). The funding/basis **carry** edge is
  real but **marginal** (~4.7%/yr on capital after financing; flips negative under a modest
  risk-free-rate assumption) — not robust enough to risk capital.
- Consequence: the demo runner, real-money path, ML filter, and multi-pair live trading exist as
  **infrastructure ready for a validated strategy**, but are intentionally unused because no
  strategy has cleared the gates. This is the spec working as designed (skeptical validation
  killing false edges before any money is at risk), not missing functionality.

## Implemented (and tested)

**Phases 0–6 (historical baseline — pre-existing, verified intact):**
- Typed settings + safety config; mainnet disabled by default with all hard gates
  (`config/settings.py`). Instance isolation + `CBOT_OPUS` ownership checks (`safety/`).
- Postgres schema + Alembic migrations `0001`–`0014`; repositories; `Decimal` precision; every
  operational record tagged with `bot_instance_id` (`db/`).
- Bybit historical loader + public market data, normalized klines, data-quality / stale-data
  checks, deterministic replay (`data/`, `exchange/bybit/public.py`).
- Backtest engine + baseline strategy interface + conservative cost/fill model + metrics
  (`backtest/`, `analytics/metrics.py`).
- Deterministic risk engine with reason codes, risk-at-stop sizing, min-order-size protection,
  loss/drawdown limits, emergency stop (`risk/`).
- Paper + shadow runners; operational recorder; no real orders in those modes (`execution/`).

**Phase 7 — Dashboard v1 (done):** FastAPI app with auth (`dashboard/`). All health/status/config,
positions/orders/fills/trades/signals/decisions, performance (summary, equity curve, drawdown,
daily, breakdowns, by-regime, by-symbol), logs, audit routes, plus authenticated control routes
(pause/resume/emergency-stop/clear/flatten). Single-file Jinja UI with vendored ECharts; interactive
analytics filterable by session/mode/symbol/strategy/period.

**Phase 8 — Bybit demo execution (done):** real authenticated demo client against
`api-demo.bybit.com` (`exchange/bybit/demo.py`): place/cancel/reduce-only/SL/TP, reconciliation,
duplicate-order prevention, `CBOT_OPUS` idempotency keys. Full demo runner
(`execution/demo_runner.py`, `demo_session.py`, `demo_account_stream.py`) wired through
strategy → risk → demo order, with a private-WS account stream recording fills/positions.
Dry-run by default (`scripts/run_demo.py`).

**Phase 9 — VPS deployment (done):** Docker Compose (`dashboard`, `migrate`, `postgres`,
`collector`), localhost-bound ports, healthchecks, restart policy, backup/restore scripts, and docs
(`docs/deployment_vps.md`, `vps_caddy_cloudflare.md`, `incident_response.md`).

**Phase 10 — Execution-aware advanced backtesting (done):** walk-forward, in-sample/out-of-sample
split with a conservative **Gate A** (`backtest/gate_a.py`, `multi_symbol.py`), cost sensitivity,
performance by regime/session/side/strategy version, feature + no-trade-reason logging.

**Phase 11 — Regime detection (done):** rule-based detector using only past/current data, stored
with every signal/decision/trade, no-trade regimes as first-class decisions, fixture tests
(`features/regime.py`, `regime_stable.py`, `docs/regime_detection.md`).

**Phases 12–13 — Strategy candidates (implemented, NOT validated):**
`VolatilityExpansionBreakoutStrategy` (`strategies/volatility_breakout.py`) and
`RegimeTrendContinuationStrategy` (`strategies/trend_continuation.py`) — documented contracts,
reason codes, tests, regime-gated, disabled for demo/live. **Both net-negative OOS so far.**

**Phase 14 — Strategy registry + inspectable router (done):** `ValidationStatus` → allowed-modes
policy (`strategies/registry.py`); a router that logs regime, candidates, eligible/rejected, chosen
strategy, and refuses disabled/invalid/unvalidated strategies (`strategies/router.py`, `/router`
route).

**Phase 15 — Range mean-reversion VWAP challenger (done, disabled by default):**
`strategies/mean_reversion.py` — blocked outside range/low-trend regimes; no averaging-down /
martingale / grid; tests prove it is blocked in trend/expansion regimes.

**Phase 16 — Controlled ML trade-quality filter (offline only):** dataset builder, label/split,
model, evaluation, registry, filter (`ml/`, `scripts/train_ml_filter.py`). **Offline-only:** it is
**not** imported by any live/execution path, cannot place trades, and cannot go live without
champion/challenger promotion. Unused pending a candidate-trade dataset from a validated strategy.

**Phase 17 — Multi-pair (paper only):** `PortfolioPaperRunner` + centralized portfolio risk
manager with a breakeven-aware open-risk budget (`execution/portfolio_runner.py`, `portfolio/`).
Per-symbol config and kill-switch exist. Live multi-pair is not exercised (no validated strategy).

## Added beyond — or in contrast to — the original spec

- **Funding / basis carry research direction (NOT in the original roadmap).** Adopted after every
  directional OHLCV candidate failed Gate A (gross edge covered only 2–31% of the ~17 bps
  round-trip cost wall). Full carry stack: `analytics/{funding_carry,basis_carry,carry_financing,
  carry_validation}.py`, `strategies/carry.py`, `execution/carry*`, dashboard `/carry` routes, and
  `docs/funding_carry.md`. **Verdict so far:** funding edge ≈7–13%/yr by window, but all-in (basis +
  financing/cost-of-capital) ≈4.7%/yr on capital and **marginal** — fragile to the risk-free-rate
  assumption — so not promoted.
- **Alternative regime detectors beyond the MA-based one (extends Phase 11).** `adx` (ADX/DMI) and
  `choppiness` (Choppiness Index + Donchian) non-MA detectors, selectable per run
  (`features/regime_indicators.py`). Measured finding: the detector's **direction** axis is not
  predictive; the **volatility** axis works; ~23.5% regime jitter.
- **Run isolation via Trading Sessions (extends the data model).** Every run gets a `session_id`;
  operational records and analytics are scoped per run/session/mode so data from different runs is
  never mixed into one "lake" (`db/models.py TradingSession`, migrations `0012`/`0014`).
- **Full experiment harness on the dashboard (extends Phase 7).** Run / sweep / screen-variants →
  run-suites (anti-exponential screen-then-combine), a serial FIFO background worker with live
  per-run + batch progress %, cooperative cancellation, **durable pause that survives redeploy**,
  and self-healing recovery that re-queues orphaned jobs but leaves the worker paused
  (`dashboard/experiment_jobs.py`, `docs/experiment_workflow.md`, `strategy_experiments.md`).
- **Real Bybit WebSockets (implementation choice for Phase 3/8 live data).** Public WS + live
  collector service, and an auth'd private WS (`exchange/bybit/{websocket,private_websocket,
  signing}.py`, `data/live_collector.py`, `scripts/run_collector.py`).
- **Configurable timeframe** for backtest / paper / live (no longer hardcoded to one TF).
- **Backtest capital decoupled from the $100 assumption (in contrast to spec §1/§10).** Backtests
  default to **$100,000** (configurable per run) because at $100 the exchange minimum order size
  forces each position far above the intended per-trade risk, blows the account, trips the
  drawdown limit, and stalls the run — distorting the *measurement*. **Real-money/demo trading
  still uses the conservative $100 setting**; only measurement changed. See
  `docs/experiment_workflow.md`.

## NOT implemented (intentionally — gated on a validated strategy)

- **Phase 18–19 — Mainnet:** there is **no mainnet execution adapter**. Only the config-level hard
  gates exist (and tests prove mainnet is blocked by default). Cannot proceed: no mainnet adapter,
  the runner is paper/shadow/demo only, and — decisively — no strategy has positive validated
  expectancy to justify real capital.
- **Phase 20 — Production hardening:** partial. Backups, healthchecks, restart policy, and incident
  docs exist; drift detection / automatic-pause-on-anomaly / alerting are not built.
- **ML in the live loop:** offline training/eval only; never wired to execution (by design).
- **Live/demo trading of any strategy:** nothing is enabled — no candidate has cleared Gate A → E.

## What to do next (per the roadmap and the evidence)

The bottleneck is **research, not plumbing**: find a strategy with positive expectancy after costs.
Until then, do not build mainnet, do not enable any strategy for demo/live, and do not weaken the
gates. Productive directions: diagnose *why* the suites lose (cost breakdown, per-regime
break-even), new candidate strategies/features, or a fresh carry slice — all measured through the
existing OOS gate before anything is promoted.
