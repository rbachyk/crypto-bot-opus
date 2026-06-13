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
safety check failed, unknown state). The risk-sizing engine that consumes the rest
is **(planned)**.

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
