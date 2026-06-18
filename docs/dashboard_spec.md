# Dashboard Spec (Opus) — Phase 7

> **Claude Opus implementation.** Status: **implemented (Phase 7, v1).** A FastAPI
> app over the persisted operational records with HTTP Basic auth and protected
> controls. It is **read-mostly**: no exchange orders, no Bybit private API, no
> credentials beyond dashboard auth. Mainnet remains disabled.

## Running

```bash
# Localhost-only (Caddy reverse-proxies on the VPS); needs DATABASE_URL + migrations
uv run python scripts/run_dashboard.py            # 127.0.0.1:<DASHBOARD_PORT=8503>
```

The app (`crypto_trading_bot.dashboard.create_app(settings, database=...)`) serves
both the JSON API and a minimal HTML dashboard at `/`.

## Authentication

- **HTTP Basic** at the app level, complementing Caddy Basic Auth at the edge (see
  [`vps_caddy_cloudflare.md`](vps_caddy_cloudflare.md) — both layers recommended).
- Enabled whenever `DASHBOARD_AUTH_ENABLED=true`. Every route **except `/health`**
  requires valid credentials, including the HTML page and all control routes.
- Verifies a bcrypt `DASHBOARD_AUTH_PASSWORD_HASH` (e.g. from `caddy hash-password`)
  if set, else a plaintext `DASHBOARD_AUTH_PASSWORD`; constant-time comparison.
- Credentials are never logged or returned. `/config` returns only
  `Settings.safe_public_config()` — **no secrets**.

## Routes

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /health` | public | liveness (`{status, bot_instance_id}`) |
| `GET /status` | ✅ | full bot/account status (see below) |
| `GET /config` | ✅ | safe public config (no secrets) |
| `GET /positions` | ✅ | positions (`?open_only=true`) |
| `GET /orders` `GET /fills` | ✅ | order/fill records |
| `GET /trades` | ✅ | closed trades + filters |
| `GET /signals` `GET /decisions` | ✅ | strategy signals / decisions |
| `GET /performance/summary` | ✅ | metrics (below) |
| `GET /performance/equity-curve` | ✅ | realized equity points |
| `GET /performance/drawdown` | ✅ | drawdown curve + max drawdown |
| `GET /performance/by-regime` | ✅ | closed-trade metrics grouped by entry regime |
| `GET /regime` | ✅ | current `RegimeSnapshot` from latest klines (`null` if no data) |
| `GET /strategies` | ✅ | strategy registry metadata (Phase 14) |
| `GET /router` | ✅ | current router decision (selection only; risk stays final authority) |
| `GET /models` | ✅ | ML model registry metadata (Phase 16; none demo/live-approved) |
| `GET /symbols` | ✅ | per-symbol config + status (Phase 17; only ETHUSDT enabled) |
| `GET /portfolio` | ✅ | portfolio snapshot (counts, enabled symbols, emergency/pause) |
| `GET /performance/by-symbol` | ✅ | closed-trade metrics grouped by symbol |
| `GET /gate-a` | ✅ | latest stored Gate A backtest results (evidence only; never enables demo/live) |
| `GET /carry` | ✅ | latest funding/basis carry research (evidence only) |
| `GET /carry/runs` | ✅ | dashboard-triggered paper carry runs (status + performance) |
| `POST /carry/run` | ✅ | **launch a paper carry backtest as a background job** |
| `GET /strategies/families` | ✅ | available strategies grouped by family (trend/range/breakout) |
| `GET /experiments` | ✅ | stored strategy experiments (multi-symbol combined backtests) for comparison |
| `POST /experiments/run` | ✅ | **launch a multi-symbol combined backtest as a background job** |
| `GET /logs/recent` `GET /audit` | ✅ | audit log (`?event_type=`) |
| `POST /bot/pause` `…/resume` | ✅ | toggle new-entries-paused |
| `POST /bot/emergency-stop` `…/clear-emergency-stop` | ✅ | toggle emergency stop |
| `POST /bot/flatten` | ✅ | record a flatten request (Phase 8 executes) |

All records are scoped to this instance's `bot_instance_id=opus`.

## Background jobs (carry runs, strategy experiments)

Heavy backtests must not run synchronously in a web request. `POST /carry/run` and
`POST /experiments/run` therefore **store a `queued` row and execute the job off the request**
via an injectable scheduler (a daemon thread in production; inline in tests) — the status moves
`queued → running → completed/failed` and the dashboard polls the `GET` route. The data fetch is
injectable so tests run deterministically with synthetic data (no network, no threads). See
[`strategy_experiments.md`](strategy_experiments.md). Both are **research/comparison only** — a
good result never enables a strategy for demo/live (promotion stays gate-controlled).

### `/trades` filters

`start`, `end` (ISO-8601 UTC; invalid → `400`), `symbol`, `side`, `strategy`,
`mode`, `limit`, `offset`.

### `/status` fields

bot status; environment; trading mode; exchange; bot instance ID; active symbols;
current positions; current equity; realized / unrealized / daily / weekly P&L;
open risk; active strategy + version; **current regime** + full `regime_snapshot`
(Phase 11; classified read-only from the latest stored klines, `null` if no market
data); last decision; last data timestamp; risk state; emergency-stop state.

The regime surface is read-only and never gates orders here — it labels/explains
only; the deterministic risk engine remains the sole authority on entries.

## Strategy registry & router (Phase 14)

`GET /strategies` returns registry metadata per strategy: `name`, `version`,
`config_version`, `enabled`, `enabled_for_live`, `validation_status`, `allowed_regimes`,
`allowed_trading_modes`, `symbols`, `priority`, `is_champion`/`is_challenger`,
`disabled_reason`/`promotion_blocked_reason`, `notes`. `GET /router` returns the current
`RouterDecision` for the instance's `default_symbol` and configured `trading_mode`:
detected regime, candidate / eligible / rejected strategies (each with a reason code),
the chosen strategy + version/config/validation, or a `no_trade_reason`. Both are
**read-only and authenticated**; the router *selects only* and never places orders — the
risk engine stays the final authority. Enable/disable and promotion controls are
**planned** (and will be authenticated + audited); they are not exposed in this phase.

`GET /models` (Phase 16) returns ML model registry metadata: `name`, `version`,
`feature_set_version`, `label_def_version`, `trained`, `status`, `dataset_version`,
training/validation/test periods, `metrics`, and `allowed_trading_modes`. Read-only and
authenticated. **No training or promotion controls are exposed** (training is offline via
`scripts/train_ml_filter.py`), and no model is approved for demo/live.

`GET /symbols` / `GET /portfolio` / `GET /performance/by-symbol` (Phase 17) expose
multi-pair state read-only and authenticated: per-symbol config + status (enabled,
allowed modes, caps, pause/kill, open positions, realized P&L), a portfolio snapshot
(enabled symbols, total open positions, emergency/pause flags, total open risk), and
per-symbol performance. **Only ETHUSDT is enabled by default.** Symbol pause/enable/disable
and kill-switch **control** routes are **planned** (they will be authenticated + audited);
they are not exposed in this phase. No mainnet-activation controls are exposed.

`GET /gate-a` returns the **latest stored Gate A run**: per-strategy out-of-sample +
full-window metrics, pass/fail with failed-check reasons, by-regime/by-side breakdowns,
and an overall `passed/total`. The dashboard page renders this as a table. It is purely
**read-only evidence** — a `passed` strategy is **not** thereby enabled for paper/demo/live
(promotion stays a manual `validation_status` change). Gate A **runs are launched offline**
via `scripts/run_gate_a.py` (a multi-year backtest is far too heavy to trigger
synchronously from a web request); a background/scheduled-trigger control is **planned**.

## Performance metrics

`dashboard/performance.py` computes from persisted `ClosedTrade` rows (Decimal-exact;
formulas per CLAUDE.md): trade count, win/loss rate, net profit, gross profit/loss,
total fees/funding, average win/loss, largest win/loss, **profit factor**,
**expectancy**, **expectancy in R**, average R, **planned vs realized RR**, equity
curve, **max drawdown** (+ %). Reuses `analytics.metrics` for equity/drawdown.

## Operational controls

Control routes flip **persisted** flags in `bot_control_state` (one row per
instance) and record an audit event. A trading loop consults these flags; the
dashboard never places orders. `flatten` records the request and reports open
positions — actual position flattening lands with demo execution in **Phase 8**.

## Security & deployment

- Bind to **`127.0.0.1`** only; never expose raw ports publicly — Caddy reverse
  proxies `crypto-bot-opus.datonum.com` → `127.0.0.1:8503`.
- Auth required for demo/mainnet-style deployments (enforced by `Settings`).
- Secrets never exposed; `Decimal` preserved as strings in JSON.

## Out of scope (Phase 7)

No real order placement, no Bybit private API, no live/demo execution, no ML, no
new strategies. The `flatten` control is a recorded request only until Phase 8.
