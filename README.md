# crypto-trading-bot — Claude Opus implementation

An autonomous, risk-controlled crypto **futures** trading platform for Bybit.

> **This is the Opus implementation.** The Codex (`crypto-trading-bot-codex`) and
> Claude (`crypto-trading-bot-claude`) implementations are **separate codebases**.
> Clean A/B/C comparison requires **separate Bybit demo accounts or subaccounts**;
> running multiple implementations against the same account and symbol is **unsafe**
> for clean comparison (see [`docs/ab_comparison.md`](docs/ab_comparison.md)).

The product name is `crypto-trading-bot` and the Python package is
`crypto_trading_bot` (the package is **not** renamed to include "opus").

## Status — Phases 0–17 implemented

Implemented so far:

- Repository scaffold + master plan docs (Phase 0).
- Python project skeleton, typed/validated settings, structured logging, core
  domain enums/models, deterministic pre-trade gates, instance-isolation and
  order-ownership checks, and a safety test suite (Phase 1).
- PostgreSQL persistence: SQLAlchemy 2.x models, Alembic migrations, repositories,
  and Decimal-exact storage for all operational records (Phase 2).
- **Public** market-data ingestion: Bybit public kline adapter (no API key),
  historical downloader for ETHUSDT (1m/5m/15m/1h), normalized/validated `Kline`
  storage, data-quality checks (duplicates, gaps, staleness), and deterministic
  replay (Phase 3).
- **Backtest framework:** a deterministic strategy interface + one baseline
  strategy, a candle-based engine with conservative fees/spread/slippage and
  intrabar ambiguity handling, and an after-cost performance-metrics module
  (expectancy, profit factor, R multiples, drawdown, equity curve) (Phase 4).
- **Deterministic risk engine:** the **final authority** over trade proposals —
  risk-at-stop sizing for ~$100, loss/drawdown/exposure limits, stop-distance and
  spread filters, the full `RejectReason` catalogue, and explainable decisions
  tagged `bot_instance_id=opus`. Anti-martingale; never escalates risk (Phase 5).
- **Paper & shadow trading (simulated):** strategy → risk engine → simulated
  execution. Paper records simulated orders/fills/positions/closed-trades/P&L;
  shadow records theoretical order intents + accepted/rejected/no-trade decisions
  (no fills/positions). **No real orders, no private API, no credentials** (Phase 6).
- **Authenticated dashboard / read API:** FastAPI over the persisted records —
  status, trade history with filters, performance analytics (profit factor,
  expectancy, RR, equity/drawdown curves), audit, and **authenticated** pause /
  emergency-stop / flatten controls. Read-mostly; secrets never exposed (Phase 7).
- **Bybit DEMO execution:** signed demo private-API adapter + `DemoBroker` behind
  the risk engine — place/cancel/flatten, reconciliation, idempotent `CBOT_OPUS`
  client IDs, emergency-stop blocking. **Demo/test only — never mainnet**; demo
  credentials are separate from mainnet keys and never exposed (Phase 8).
- **VPS deployment:** Docker Compose (PostgreSQL + persistent volume, one-shot
  migrations, dashboard) with host ports bound to **`127.0.0.1` only**, healthchecks,
  restart policies, backup/restore, and Caddy/Cloudflare docs (Phase 9).
- **Execution-aware backtesting:** configurable bps costs + funding, deterministic
  `config_version`, chronological out-of-sample split + walk-forward, a
  parameter-sensitivity diagnostic (not an optimizer), and performance breakdowns by
  side/strategy/version/session. After-cost net P&L only (Phase 10).
- **Market regime detection v1:** a rule-based, deterministic, **no-look-ahead**
  detector (trend up/down, range, volatility expansion/compression, and no-trade
  regimes) that **classifies and explains only** — it never places orders or overrides
  the risk engine. Regime is tagged at the decision bar onto decisions/closed trades
  and surfaced on the dashboard; no-trade regimes are marked non-tradeable (Phase 11).
- **First serious strategy candidate:** `VolatilityExpansionBreakoutStrategy` —
  compression → expansion → directional confirmation → execution/cost filter. Regime-
  aware, deterministic, no-look-ahead, with explicit reason codes + feature snapshots
  on every entry/no-trade. **Disabled for demo/live by default** until validation gates
  pass; backtest only via `--strategy vol_breakout` (Phase 12).
- **Second strategy candidate:** `RegimeTrendContinuationStrategy` — confirmed trend
  regime → statistically valid (ATR-normalized) pullback → continuation trigger →
  execution/cost filter. Strict regime-derived side (`trend_up` → long only,
  `trend_down` → short only). **Disabled for demo/live by default**; backtest only via
  `--strategy trend_continuation` (Phase 13).
- **Strategy registry + inspectable router:** controlled, explainable, regime- and
  validation-aware strategy selection. Filters by enabled status, regime, trading mode,
  and `validation_status`; returns a structured decision (candidate/eligible/rejected +
  reason codes, chosen strategy, or a no-trade reason). Backtest-only candidates are
  never selectable for paper/shadow/demo/live; the risk engine stays the final
  authority. Read-only `GET /strategies` and `GET /router` on the dashboard (Phase 14).
- **Mean-reversion challenger:** `RangeMeanReversionVWAPStrategy` — **range-only**,
  countertrend: stretch from a rolling VWAP/mean → failed-continuation rejection → bounded
  revert to VWAP. **No averaging down / martingale / grid** (constitutional, stateless).
  A **disabled-by-default `backtest_only` challenger**; blocked in all trend / expansion /
  no-trade regimes; backtest only via `--strategy mean_reversion` (Phase 15).
- **Controlled ML trade-quality filter (offline):** rule-based strategies generate
  candidates; an **offline-trained** model may only **approve/reject** them — it never
  generates signals, sizes trades, or bypasses the router/risk engine. Candidate dataset
  builder, conservative ambiguity-safe labels, chronological 60/20/20 split, pure-Python
  baseline + logistic-regression models, an evaluation report, and a model registry where
  **no model is demo/live-approved**. Read-only `GET /models`; offline research via
  `scripts/train_ml_filter.py` (Phase 16).
- **Multi-pair architecture foundation:** one **pair agent per symbol** (candidates only —
  no execution) under a **centralized portfolio risk manager** that wraps the deterministic
  risk engine and adds portfolio caps (per-symbol + total risk-at-stop, per-symbol + total
  positions, correlated `crypto_major` exposure) and scoped controls (global pause /
  emergency stop block all; symbol pause/kill blocks one). **Only ETHUSDT is enabled by
  default**; additional symbols are disabled; no symbol allows mainnet. Read-only
  `GET /symbols` / `GET /portfolio` / `GET /performance/by-symbol` (Phase 17).

**Not yet implemented** (planned — do not assume these exist):
mainnet preparation (Phase 18), minimal mainnet (Phase 19), production hardening
(Phase 20), and live mainnet trading. See
[`docs/implementation_plan.md`](docs/implementation_plan.md) for the phase roadmap.

> Phase 3 is **public data only** and Phase 4 is **backtest only** — no private
> Bybit API, no orders, no risk engine, no paper/shadow/demo/live trading. The
> baseline strategy is for **framework validation**; positive backtests do **not**
> prove live profitability. **OHLCV alone is not sufficient** for realistic 1m
> execution. Mainnet remains disabled by default.

## Safety at a glance

- **Mainnet trading is disabled by default.** It requires *every* hard gate:
  `ENVIRONMENT=mainnet`, `TRADING_MODE=live_mainnet`,
  `ENABLE_MAINNET_TRADING=true`,
  `MAINNET_ACKNOWLEDGEMENT="I understand this can lose real money"`, valid mainnet
  API keys (no withdrawal permission), conservative risk config, emergency stop
  inactive — all enforced at settings-construction time.
- Safe modes only by default: `backtest`, `paper`, `shadow`, `bybit_demo`.
- Conservative defaults sized for a **~$100** account.
- Secrets come only from environment variables / excluded secret files and are
  never printed by status output or logs.

See [`docs/safety.md`](docs/safety.md) for the full rule set.

## Default instance values (Opus)

| Setting | Value |
| --- | --- |
| `BOT_INSTANCE_ID` | `opus` |
| `BOT_NAME` | `crypto-trading-bot-opus` |
| `ORDER_CLIENT_ID_PREFIX` | `CBOT_OPUS` |
| `API_PORT` | `8003` |
| `DASHBOARD_PORT` | `8503` |
| `PUBLIC_DASHBOARD_URL` | `https://crypto-bot-opus.datonum.com` |

The bot only manages orders whose client-order-ID carries its own prefix and
rejects foreign prefixes such as `CBOT_CODEX` and `CBOT_CLAUDE`.

## Requirements

- Python **3.11+**
- [`uv`](https://docs.astral.sh/uv/) (recommended)
- **PostgreSQL** for persistence (Phase 2). The test suite defaults to a
  throwaway SQLite file, so a database is not required just to run tests.

## Quickstart

```bash
# Create an isolated environment and install with dev tooling
uv venv --python 3.11
uv pip install -e '.[dev]'

# Configure (copy and edit — never commit your real .env)
cp .env.example .env

# Validate config and print the SAFE public status (no secrets, no orders)
uv run crypto-trading-bot

# Lint, type-check, and test
uv run ruff check .
uv run mypy
uv run pytest
```

`uv run crypto-trading-bot` loads settings, runs all safety validation, and prints
the safe public config plus the current mainnet-gate status. It never places
orders.

## Database & migrations (Phase 2)

Set `DATABASE_URL` in your `.env` (it is treated as a secret and never printed),
then run Alembic migrations. The URL is supplied to Alembic at runtime, so no
credentials live in `alembic.ini`.

```bash
# Example local Postgres for the Opus instance (its OWN database `crypto_bot_opus`
# — do not share with the codex/claude instances)
createdb crypto_bot_opus
export DATABASE_URL="postgresql+psycopg://USER:PASSWORD@localhost:5432/crypto_bot_opus"

# Apply migrations
uv run alembic upgrade head

# Roll back if needed
uv run alembic downgrade -1
```

Money/price/quantity/fee/P&L/risk values are stored Decimal-exact
(`NUMERIC(38,18)` on Postgres). See [`docs/data_model.md`](docs/data_model.md) for
the full schema. Tests use SQLite by default; set `TEST_DATABASE_URL` to run them
against Postgres instead:

```bash
TEST_DATABASE_URL="postgresql+psycopg://USER@localhost:5432/cbot_opus_test" uv run pytest
```

## Market data (Phase 3 — public data only)

Bybit **public** klines only: no API key, no orders, no trading decisions. Requires
`DATABASE_URL` and a migrated schema (`uv run alembic upgrade head`).

```bash
# Download historical 1m ETHUSDT klines into the database
uv run python scripts/download_history.py \
    --symbol ETHUSDT --timeframe 1m \
    --start 2026-06-01T00:00:00Z --end 2026-06-01T06:00:00Z

# Validate stored data: duplicates, gaps, staleness (exit code 1 if issues)
uv run python scripts/validate_market_data.py --symbol ETHUSDT --timeframe 1m
```

Klines are stored Decimal-exact with timezone-aware UTC timestamps and a unique
natural key `(exchange, symbol, timeframe, open_time)`, so re-downloading is
idempotent and replay is deterministic.

> **OHLCV alone is not sufficient** for realistic 1m execution (intrabar stop/target
> order is unknown). Realistic 1m fills later need spread, best bid/ask, trades, or
> order-book data.

## Backtesting (Phase 4 + Phase 10 + Phase 12 — framework validation only)

A deterministic, conservative, candle-based backtester. Net results are **after fees +
spread + slippage + funding**; signals fill at the next bar's open (no lookahead); a
candle that touches both stop and target is resolved to the **stop** (worst case, never
target-first) and flagged ambiguous. R multiple = `net_pnl / initial_risk`. Four
strategies are selectable via `--strategy`: `ma_pullback` (Phase 4 baseline),
`vol_breakout` (`VolatilityExpansionBreakoutStrategy`, Phase 12),
`trend_continuation` (`RegimeTrendContinuationStrategy`, Phase 13), and
`mean_reversion` (`RangeMeanReversionVWAPStrategy`, Phase 15 range challenger). All three
candidates are **disabled for demo/live** (backtest validation only).

```bash
# From stored Phase 3 data (needs DATABASE_URL + downloaded klines)
uv run python scripts/run_backtest.py --symbol ETHUSDT --timeframe 1m

# From a JSON fixture (no database required)
uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json

# Phase 10: configurable costs (bps) + chronological out-of-sample split
uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json \
    --taker-fee-bps 5.5 --spread-bps 2 --slippage-bps 2 --funding-bps-8h 1 --oos-split 0.7

# Phase 12 / 13 / 15: the strategy candidates (with by-regime breakdown)
uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json \
    --strategy vol_breakout
uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json \
    --strategy trend_continuation
uv run python scripts/run_backtest.py --source fixture --fixture-file candles.json \
    --strategy mean_reversion

# Gate A for ALL strategies over real history (downloads from 2020, stores results,
# shows them on the dashboard at GET /gate-a). Evidence only — never enables demo/live.
uv run python scripts/run_gate_a.py --symbol ETHUSDT --timeframe 1h --start 2020-01-01T00:00:00Z

# ...or backtest your own OHLCV CSV files (Bybit exports; .csv/.csv.gz; header sniffed,
# epoch s/ms/µs or ISO timestamps; multi-file concat + dedupe). Use --no-store for no DB.
uv run python scripts/run_gate_a.py --symbol ETHUSDT --timeframe 1m \
    --csv-file data/ETHUSDT_1m_*.csv
```

> Gate A is **research evidence, not authorization**: a `passed` strategy is **not**
> thereby enabled for paper/demo/live — promotion stays a manual `validation_status`
> change after human review. On real data the unvalidated candidates are unlikely to pass.

Output includes a trade log (with `strategy_version`/`config_version`), metrics
(net profit, fees/spread/slippage/**funding**, expectancy + expectancy in R, profit
factor, R multiples, equity/drawdown), the cost-model signature, performance
**breakdowns** (by side/strategy), and an optional **in-sample vs out-of-sample**
report. A parameter-sensitivity foundation (`backtest.parameter_sensitivity`) and
walk-forward windows are available programmatically.

> **This is a framework, not a profitable strategy.** Positive backtest results do
> **not** prove live profitability (even after costs). No risk engine in the loop,
> no paper/shadow/demo/live trading, no private API, no orders; mainnet disabled.

## Risk engine (Phase 5 — final authority)

The deterministic `risk.RiskEngine` decides whether and how much to trade. It is
pure (no I/O, no orders, no exchange) and **prefers no trade over violating risk**.

```python
from decimal import Decimal
from crypto_trading_bot.domain.enums import PositionSide
from crypto_trading_bot.risk import RiskEngine, TradeProposal, AccountState

engine = RiskEngine()  # conservative ~$100 defaults; bot_instance_id="opus"
decision = engine.evaluate(
    TradeProposal("ETHUSDT", PositionSide.long, Decimal("2000"), stop_loss=Decimal("1980")),
    AccountState.fresh(Decimal("100")),
)
# decision.approved, decision.approved_quantity, decision.reason (a RejectReason)
```

- **Risk-at-stop sizing** off *current* equity (default 0.5%): **anti-martingale**
  — smaller after losses, never larger. No averaging/grid/leverage escalation; no
  compounding.
- Hard limits: daily 3% / weekly 6% / total-drawdown 15%, max consecutive losses,
  max open positions, max leverage 2×, spread and stop-distance bounds.
- **Minimum order size** that would require exceeding the risk budget causes
  **rejection**, never an up-size.
- Every decision is explainable (a `RejectReason` code) and tagged
  `bot_instance_id=opus`.

> Phase 5 is the **risk engine only** — no paper/shadow/demo/live trading, no Bybit
> private API, no order placement. Mainnet remains disabled by default.

## Paper & shadow trading (Phase 6 — simulated only)

Runs strategy → risk engine (final authority) → **simulated** execution. **No real
exchange orders, no Bybit private API, no credentials.** Requires `DATABASE_URL`
(+ migrated schema) for the `db` source, or a JSON fixture.

```bash
# Paper: simulated internal orders, fills, positions, closed trades, P&L
uv run python scripts/run_paper.py --symbol ETHUSDT --timeframe 1m

# Shadow: theoretical order intents + recorded decisions only (no fills/positions)
uv run python scripts/run_shadow.py --source fixture --fixture-file candles.json
```

Every record is persisted under `bot_instance_id=opus`; simulated client-order-IDs
use `CBOT_OPUS` (foreign prefixes are refused); rejected and no-trade decisions are
recorded with explicit reason codes; runs are deterministic on fixture data.

> Both modes are **simulated** and do **not** prove live profitability. Bybit
> **demo** execution begins only in Phase 8. Mainnet remains disabled.

## Dashboard / read API (Phase 7 — authenticated, read-mostly)

A FastAPI app over the persisted records: status (incl. **current regime**), trade
history with filters, performance analytics (profit factor, expectancy, RR,
equity/drawdown curves, and a **by-regime** breakdown), a read-only **`/regime`**
classification of the latest klines, **`/strategies`** + **`/router`** (registry
metadata and the current strategy-selection decision), **`/models`** (ML model registry;
none demo/live-approved), **`/symbols`** + **`/portfolio`** (per-symbol config + portfolio
snapshot; only ETHUSDT enabled), **`/gate-a`** (latest stored backtest-validation
results — evidence only), audit, and **authenticated** pause / emergency-stop / flatten
controls. It places **no exchange orders**, uses **no Bybit private API**, and
never exposes secrets.

```bash
# Requires DATABASE_URL + migrated schema. Binds to 127.0.0.1 only.
uv run python scripts/run_dashboard.py            # 127.0.0.1:8503

# HTTP Basic: DASHBOARD_AUTH_USERNAME + DASHBOARD_AUTH_PASSWORD (or _HASH)
curl -s -u admin:secret http://127.0.0.1:8503/status
curl -s http://127.0.0.1:8503/health             # /health is public
```

> Raw ports must **not** be exposed publicly — Caddy reverse-proxies
> `crypto-bot-opus.datonum.com` → `127.0.0.1:8503`. See
> [`docs/dashboard_spec.md`](docs/dashboard_spec.md) and
> [`docs/vps_caddy_cloudflare.md`](docs/vps_caddy_cloudflare.md).

## Project layout

```
src/crypto_trading_bot/
  config/        # typed Settings + safety validation
  domain/        # enums + lightweight models incl. market_data (no I/O)
  safety/        # deterministic pre-trade gates + order-ownership checks
  exchange/      # PUBLIC market-data adapters (Bybit kline)
  data/          # market-data storage, quality checks, replay, downloader
  strategies/    # Strategy interface, baseline + 3 candidates, registry + router
  ml/            # OFFLINE controlled ML trade-quality filter (approve/reject only)
  portfolio/     # multi-pair: per-symbol config, pair agents, centralized portfolio risk
  backtest/      # candle-based engine, conservative costs, candle sources
  analytics/     # deterministic performance metrics, equity/drawdown curves, breakdowns
  features/      # rule-based market regime detector (classifies/explains only)
  risk/          # deterministic risk engine (final authority, risk-at-stop sizing)
  execution/     # paper & shadow trading — SIMULATED only (broker/recorder/runner)
  dashboard/     # authenticated FastAPI read API + minimal UI (Phase 7)
  db/            # SQLAlchemy models, Decimal-safe types, repositories, session
  logging_config.py
  cli.py
migrations/      # Alembic env + versioned migrations
scripts/         # download_history, validate_market_data, run_backtest, run_paper, run_shadow, run_dashboard
tests/           # safety + persistence + market-data + backtest + risk + execution + dashboard
docs/            # master plan, architecture, safety, data model, strategy contract, dashboard spec
```

## VPS deployment (Phase 9 — Docker Compose)

Docker Compose runs PostgreSQL (persistent volume), one-shot migrations, and the
authenticated dashboard/API bound to **`127.0.0.1:8503` only**. Caddy reverse-proxies
`https://crypto-bot-opus.datonum.com` → `127.0.0.1:8503`. Raw ports are **never**
exposed publicly; mainnet stays disabled.

```bash
cp .env.opus.example .env.opus          # placeholders only in the example; edit secrets
docker compose --env-file .env.opus up -d --build   # migrate runs, then dashboard
docker compose --env-file .env.opus ps              # status + health
curl -fsS http://127.0.0.1:8503/health              # {"status":"ok","bot_instance_id":"opus"}
docker compose --env-file .env.opus logs -f         # logs
./scripts/backup_db.sh                              # backups/crypto_bot_opus_<ts>.sql.gz
docker compose --env-file .env.opus down            # stop (keeps the pgdata volume)
```

(Or use the `make` targets: `make up`, `make ps`, `make logs`, `make migrate`,
`make health`, `make backup`.) Required env: `POSTGRES_PASSWORD`, dashboard auth
(`DASHBOARD_AUTH_PASSWORD_HASH` preferred), and `BYBIT_DEMO_API_KEY`/`_SECRET` (no
withdrawal permission). See [`docs/deployment_vps.md`](docs/deployment_vps.md) and
[`docs/vps_caddy_cloudflare.md`](docs/vps_caddy_cloudflare.md).

### Run scripts in Docker (no local Postgres)

To use the **Dockerized** Postgres for research jobs instead of a local install, a
profile-gated `tools` service runs any project script on the internal compose network
(Postgres is **never** published to the host), with your local `data/` CSVs mounted
read-only. Bring the stack up, then run Gate A in Docker:

```bash
cp .env.opus.example .env.opus                      # set POSTGRES_PASSWORD + dashboard auth
make up                                              # postgres + migrate + dashboard (all in docker)

# Gate A on your CSVs, stored in the Dockerized DB + shown at /gate-a:
make gate-a ARGS="--symbol ETHUSDT --timeframe 15m --csv-file data/ETHUSDT_15m_linear.csv"

# any script: make tools ARGS="scripts/run_gate_a.py --help"
curl -fsS -u admin:<pw> http://127.0.0.1:8503/gate-a   # results on the dashboard
```

The `tools` service is **not** started by `up` and exposes **no** host port; it reaches
Postgres at `postgres:5432` on the internal network. (Equivalent raw form:
`docker compose --profile tools run --rm tools python scripts/run_gate_a.py …`.)

## License

Proprietary — all rights reserved.
