# Safety Model

> **Claude Opus implementation** of `crypto-trading-bot`. The Codex and Claude
> implementations are separate. This document is normative: do not weaken these
> rules or the tests that enforce them.

## Non-negotiable rules

1. Mainnet trading is **disabled by default**.
2. Allowed safe modes: `backtest`, `paper`, `shadow`, `bybit_demo`.
3. Mainnet requires **all** hard gates (below).
4. Never hardcode secrets.
5. API keys come from environment variables / excluded secret files only.
6. API keys must **not** have withdrawal permission.
7. Start from a ~$100 capital assumption.
8. Risk must be conservative.
9. Prefer **no trade** over violating risk.
10. No martingale, no revenge trading, no uncontrolled averaging down, no grid
    escalation, no leverage escalation to recover losses.
11. No unrestricted online learning; the live model/config must not self-modify
    during trading.
12. ML may propose/filter; the **deterministic risk engine has final authority**.
13. Do not weaken safety tests, do not claim planned functionality is implemented,
    do not hide failing tests, never enable live trading casually.

## Mainnet hard gates

Enforced in `Settings._validate_safety_invariants` / `mainnet_gate_failures()` at
construction time. **Every** check must pass or `Settings()` raises:

- `ENVIRONMENT=mainnet`
- `TRADING_MODE=live_mainnet`
- `ENABLE_MAINNET_TRADING=true`
- `MAINNET_ACKNOWLEDGEMENT="I understand this can lose real money"` (exact)
- valid mainnet API key **and** secret present
- emergency stop inactive
- dashboard authentication enabled
- **safe risk config** within ceilings:
  - `0 < RISK_PER_TRADE_PCT ≤ 2.0`
  - `MAX_LEVERAGE ≤ 10`
  - `MAX_DAILY_LOSS_PCT ≤ 10.0`
  - `MAX_TOTAL_DRAWDOWN_PCT ≤ 30.0`

`mainnet_trading_allowed` is `True` only when the failure list is empty. By default
it is `False`. Merely flipping `ENABLE_MAINNET_TRADING=true` without a full mainnet
context is rejected.

> The ceilings above are **hard limits**, not recommendations. The shipped
> defaults are far more conservative (see below).

## Conservative defaults (~$100 account)

| Setting | Default | Rationale |
| --- | --- | --- |
| `ACCOUNT_STARTING_CAPITAL_USD` | `100` | Baseline assumption |
| `RISK_PER_TRADE_PCT` | `0.5` | ≤ 1% risk-at-stop per trade |
| `MAX_DAILY_LOSS_PCT` | `3.0` | Halt new entries on a bad day |
| `MAX_WEEKLY_LOSS_PCT` | `6.0` | Weekly circuit breaker |
| `MAX_TOTAL_DRAWDOWN_PCT` | `15.0` | Capital-preservation stop |
| `MAX_LEVERAGE` | `2` | Conservative for tiny capital |
| `ENABLE_MAINNET_TRADING` | `false` | Disabled by default |

Position sizing is based on **risk-at-stop**, not arbitrary notional (sizing engine
is a later phase).

## Pre-trade gates

`safety.gates.evaluate_entry_gates(GateContext)` is a deterministic, pure function
that blocks new entries and returns a `RejectReason`, checked most-critical-first:

1. `emergency_stop_active` → `emergency_stop_active` (takes precedence over all)
2. `not trading_enabled` → `trading_disabled`
3. `new_entries_paused` → `new_entries_paused`
4. `not exchange_connected` → `exchange_disconnected`
5. `data_age_seconds > max_data_age_seconds` → `stale_data`

The full deterministic rejection catalogue lives in `domain.enums.RejectReason`
(spread, loss limits, drawdown, consecutive losses, position conflicts, invalid /
too-small / too-large stops, risk too large, leverage too high, insufficient
balance, min-order-size vs risk, symbol/strategy/long/short disabled, mainnet
safety check failed, unknown state). The risk engine (below) consumes the rest.

## Risk engine (Phase 5)

`risk.RiskEngine.evaluate(proposal, account, market=, symbol_rules=)` is the
**deterministic, final authority** over every trade proposal — strategies and
(later) ML may only propose/filter. It is pure (no I/O, no randomness, no orders,
no exchange, no private API): identical inputs always yield the same
`RiskDecision`, which is always tagged with `bot_instance_id=opus` and an
explainable `RejectReason` on rejection. **The bot prefers no trade over violating
risk.**

**Position sizing is risk-at-stop:** quantity is sized so the loss at the stop
equals a fixed fraction (`risk_per_trade_pct`, default **0.5%**) of *current*
equity. This is **anti-martingale** — size shrinks after losses and never grows to
recover them. There is **no** martingale, revenge trading, averaging down, grid, or
leverage escalation, and **no automatic compounding** (the `allow_compounding` flag
is a disabled, documented placeholder). If the risk-sized quantity would exceed the
leverage cap, the engine **reduces** size (never raises risk); if it falls below the
exchange minimum order size, the trade is **rejected** (`min_order_size_violates_risk`)
rather than up-sized.

Checks run most-critical-first; the first failure is returned:

1. `emergency_stop_active`
2. `mainnet_safety_check_failed` (mainnet context not permitted)
3. `trading_disabled` → `new_entries_paused` → `exchange_disconnected` → `stale_data`
4. `symbol_disabled` → `strategy_disabled` → `long_disabled` / `short_disabled`
5. `spread_too_high`
6. `daily_loss_limit_reached` → `weekly_loss_limit_reached` →
   `total_drawdown_limit_reached` → `max_consecutive_losses_reached`
7. `existing_position_conflict` → `too_many_positions`
8. `invalid_stop_loss` → `stop_distance_too_small` → `stop_distance_too_large`
9. `risk_too_large` → `leverage_too_high`
10. `min_order_size_violates_risk` → `insufficient_balance`

Conservative ~$100 defaults (in `RiskConfig`, capital limits pulled from
`Settings`): risk/trade 0.5% (hard ceiling 1%), daily 3%, weekly 6%, total drawdown
15%, max leverage 2×, max open positions 1, max consecutive losses 4, max spread
0.1%, stop distance within [0.05%, 10%].

> Phase 5 is the **risk engine only** — no paper/shadow/demo/live trading, no Bybit
> private API, and no order placement. Mainnet remains disabled by default.

## Paper & shadow trading (Phase 6)

The paper/shadow runner (`execution/`) is **simulated execution only**: it places
**no real exchange orders**, uses **no Bybit private API**, and needs **no API
credentials**.

- **Paper** = simulated internal orders, fills, positions, closed trades, and P&L.
- **Shadow** = theoretical order *intents* and recorded decisions only (no fills,
  no positions) — "what would have happened" conservatively.
- The **risk engine remains the final authority**: a proposal that the engine
  rejects produces **no** simulated order; the rejection is persisted with its
  explicit `RejectReason`. Emergency stop, paused entries, and stale data all block
  new entries (via the engine), and the runner audits them.
- Every operational record carries `bot_instance_id=opus`; simulated
  client-order-IDs use `CBOT_OPUS`; foreign prefixes (`CBOT_CODEX`/`CBOT_CLAUDE`)
  are refused by the recorder.
- Fills are conservative/adverse and intrabar stop+target conflicts resolve to the
  **stop**; runs are deterministic on replayed/fixture data. Neither mode proves
  live profitability.

> Phase 6 does **not** place real orders and does **not** use the Bybit private
> API. Bybit **demo** execution begins only in Phase 8. Mainnet remains disabled.

## Dashboard auth & controls (Phase 7)

The dashboard/API (`dashboard/`) is **read-mostly** — it places no exchange orders
and uses no Bybit private API.

- **Authentication:** HTTP Basic, app-level (complements Caddy Basic Auth at the
  edge). When `DASHBOARD_AUTH_ENABLED=true`, every route except `/health` requires
  valid credentials — including the HTML page and **all** control routes. A bcrypt
  `DASHBOARD_AUTH_PASSWORD_HASH` is preferred (e.g. `caddy hash-password`), with a
  plaintext `DASHBOARD_AUTH_PASSWORD` fallback; comparison is constant-time.
- **Secret hygiene:** `/config` returns only `Settings.safe_public_config()` —
  never API keys, the dashboard password/hash, the database URL, or the mainnet
  acknowledgement. Credentials are never logged or returned.
- **Controls:** `POST /bot/{pause,resume,emergency-stop,clear-emergency-stop,
  flatten}` flip **persisted** flags in `bot_control_state` (one row per instance,
  tagged `bot_instance_id=opus`) and record an audit event. They do **not** place
  orders; `flatten` records a request only (execution arrives in Phase 8). A
  trading loop consults these flags — the risk engine remains final authority.
- **Network:** bind to `127.0.0.1` only; never expose raw ports publicly (Caddy
  reverse-proxies). Mainnet remains disabled.

## Bybit demo execution (Phase 8)

Real **demo/test** order execution — **never mainnet**.

- **Demo ≠ mainnet.** `BybitDemoExecutionClient.from_settings()` refuses a `mainnet`
  environment and uses only the demo base URL (`api-demo.bybit.com`) and **demo**
  credentials (`BYBIT_DEMO_API_KEY`/`_SECRET`). Demo never uses mainnet keys; mainnet
  never uses demo keys. Demo execution does **not** satisfy or weaken any mainnet
  hard gate, and mainnet stays disabled by default.
- **Secrets:** API keys must NOT have withdrawal permission, come only from the
  environment, are never logged (signing happens without logging the secret), and
  are never returned by `/config` (only the boolean `has_demo_credentials`).
- **Ownership / isolation:** all demo orders use `CBOT_OPUS` client-order-IDs (also
  the idempotency key). The bot places/cancels/flattens **only** `CBOT_OPUS`-owned
  orders; it refuses foreign prefixes (`CBOT_CODEX`/`CBOT_CLAUDE`) and reconciliation
  flags them without managing them.
- **Risk authority:** orders reach the broker only after risk approval; emergency
  stop blocks new demo orders; emergency flatten closes Opus-owned exposure only.
  Exchange errors are explicit and never swallowed.
- **Account-level position limitation:** Bybit positions are account-level per symbol
  and cannot be attributed to a client-order-ID prefix — flatten affects the whole
  symbol position. Clean A/B/C comparison requires **separate demo accounts/
  subaccounts**.

## VPS deployment safety (Phase 9)

Docker Compose deployment **must not** weaken any gate.

- **Localhost-only host ports.** The dashboard publishes `127.0.0.1:8503` **only**;
  PostgreSQL is not published. Caddy reverse-proxies the public hostname → the
  localhost port. Raw Docker ports are never exposed publicly. (Enforced by
  `tests/deploy/` parsing `docker-compose.yml`.)
- **Auth required.** Demo/mainnet-style deployments require `DASHBOARD_AUTH_ENABLED=
  true` plus credentials (`Settings` refuses otherwise); every route except
  `/health` requires auth, and control routes reject unauthenticated requests.
- **Secrets.** Real `.env`/`.env.opus` files are git-ignored; the committed
  templates contain placeholders only (asserted by tests). `POSTGRES_PASSWORD` and
  demo keys come from the environment; compose hardcodes no secret; `/config` and
  logs never expose secrets. Demo API keys must have **no withdrawal permission**.
- **Mainnet stays disabled.** The stack uses `ENVIRONMENT=demo` / `TRADING_MODE=
  bybit_demo` with `ENABLE_MAINNET_TRADING=false`; deployment does **not** satisfy
  or bypass the mainnet hard gates, and there is no control route that can enable
  mainnet.
- **Resilience.** `postgres`/`dashboard` use `restart: unless-stopped`; healthchecks
  (Postgres `pg_isready`, dashboard `/health`) expose no secrets and don't require
  mainnet; the DB persists in the `pgdata` volume across restarts.

## Multi-pair & centralized portfolio risk (Phase 17)

The `portfolio/` layer lets the system grow beyond one symbol **without** increasing risk
by default. It is conservative by construction:

- **Default symbol policy:** only **ETHUSDT is enabled**; any additional symbol is
  **disabled by default** (`SymbolConfig.enabled = False`) and must be explicitly enabled.
  **No symbol allows `live_mainnet`** by default — mainnet stays behind its hard gates.
- **Pair agents propose, never execute.** A `PairAgent` (one per symbol) emits *candidate*
  proposals only; it has no broker/exchange/execute path and routes every candidate to the
  centralized portfolio risk manager.
- **Centralized portfolio risk is the final authority.** `PortfolioRiskManager` wraps the
  deterministic per-trade risk engine (the sizing authority) and adds the outer gates, in
  order: emergency stop / global pause → symbol disabled / kill-switch / paused /
  mode-not-allowed → per-symbol & total position caps → **per-symbol risk-at-stop cap, total
  risk-at-stop cap, and same-group same-direction correlated-exposure cap**. It can veto an
  engine-approved trade and never approves an engine-rejected one. Conservative defaults: 1
  total position, tight total/correlated risk caps.
- **Scoped controls:** **emergency stop / global pause block all symbols**; a **symbol
  pause/kill blocks only that symbol**. Correlated crypto exposure (`crypto_major`) is
  capped so multiple same-direction positions can't silently multiply risk.
- **Records stay symbol- and instance-tagged:** operational records carry `symbol` +
  `bot_instance_id`; the Opus order prefix and foreign-prefix protection are unchanged.

> **Not multi-pair trading yet.** This is the architecture foundation: live multi-pair
> loop wiring, persisted portfolio open-risk, authenticated symbol pause/enable controls,
> and live exchange metadata are **(planned)**.

## Instance isolation

- `BOT_INSTANCE_ID` is required for `paper`, `shadow`, `bybit_demo`,
  `live_mainnet` (empty value rejected at construction).
- `ORDER_CLIENT_ID_PREFIX` is required for `bybit_demo` and `live_mainnet`.
- The bot manages only orders whose client ID carries its own prefix
  (`CBOT_OPUS`). Foreign prefixes such as `CBOT_CODEX` and `CBOT_CLAUDE` are
  rejected (`safety.ownership`).

## Secret hygiene

Secrets (`BYBIT_API_KEY`, `BYBIT_API_SECRET`, dashboard password/hash) use
`SecretStr` and the acknowledgement phrase is treated as sensitive.
`Settings.safe_public_config()` exposes only booleans about whether credentials are
configured — never their values — and is the only object that should reach status
endpoints or logs.

## Tests enforcing this model

`tests/` proves: mainnet disabled by default; unsafe mainnet config rejected;
missing acknowledgement rejected; conservative $100 defaults; emergency stop blocks
trading; stale data blocks trading; `BOT_INSTANCE_ID` required in the four modes;
`ORDER_CLIENT_ID_PREFIX` required for demo/live; ownership accepts `CBOT_OPUS` and
rejects `CBOT_CODEX`/`CBOT_CLAUDE`; dashboard auth required for demo/live-style
deployments; secrets absent from safe public config and `repr`.

`tests/risk/` proves the risk engine: a valid low-risk trade is approved; **every**
rejection reason fires (emergency stop, stale data, spread, daily/weekly/total-loss,
consecutive losses, invalid/too-small/too-large stop, risk too large, leverage too
high, insufficient balance, min-order-size, disabled long/short/symbol/strategy, too
many positions); decisions carry `bot_instance_id=opus` and a clear reason code;
size does not escalate after losses; and the mainnet gate blocks unpermitted mainnet
contexts.

`tests/execution/` proves paper/shadow: paper creates simulated decisions/orders/
fills/positions/closed-trades/P&L; shadow creates theoretical intents but **no**
fills/positions; rejected/no-trade decisions are recorded; emergency stop, paused
entries, and stale data block new entries; a risk rejection prevents any simulated
order; all records carry `bot_instance_id=opus`; client-order-IDs use `CBOT_OPUS`
and foreign prefixes are refused; and runs are deterministic on fixture data.

`tests/dashboard/` proves the dashboard: `/health` is public and every other route
(incl. controls) requires valid Basic auth; bad credentials are rejected; `/config`
exposes no secrets; performance metrics (profit factor / expectancy / RR / net /
drawdown) and equity/drawdown curves are correct; trade history honours date and
attribute filters; controls mutate persisted state and audit under `opus`; and the
dashboard imports no exchange/order-placement modules.

`tests/exchange/` and `tests/execution/` prove demo execution: HMAC signing is
deterministic; signed requests carry the API-key/sign headers but no secret in the
body; responses map correctly and exchange errors raise explicit errors; the demo
client refuses a mainnet environment and refuses foreign-prefix cancels; the broker
persists under `opus`, is idempotent, blocks orders under emergency stop, marks
exchange failures `failed`, and flattens only Opus-owned orders; reconciliation flags
foreign/unknown/missing orders and position mismatches; and demo secrets are absent
from safe config and `repr`.

`tests/deploy/` proves deployment safety: every published compose port binds
`127.0.0.1` only; PostgreSQL is not published; the DB volume, healthchecks, and
restart policies exist; the image runs as non-root; the env templates contain
placeholders only (no real secrets); a demo deployment requires dashboard auth; and
mainnet stays disabled.
