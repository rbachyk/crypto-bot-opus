# Bybit Demo Setup (Opus) — Phase 8

> **Claude Opus implementation.** Status: **implemented (Phase 8).** Demo/test
> execution only — **no mainnet**. The deterministic risk engine remains the final
> authority; strategies never call the exchange directly.

## What is implemented

A Bybit **demo** private-API adapter and execution broker:

- `exchange/bybit/` — `signing` (HMAC-SHA256), `rest` (signed GET/POST transport),
  `demo` (`BybitDemoExecutionClient`: place/cancel/query orders, fills, positions,
  wallet), `mapper` (responses → domain views + `ExecState`), `errors`.
- `execution/demo_broker.py` — `DemoBroker`: places risk-approved order intents,
  persists records, enforces ownership/idempotency/emergency-stop, and supports
  cancel + emergency `flatten`.
- `execution/reconciliation.py` — compares internal vs exchange orders/positions.
- `execution/state.py` — order lifecycle state machine (`ExecState`).

## Configure demo credentials

1. Create a **Bybit Demo Trading** account (or subaccount) and generate **demo**
   API keys. **Keys must NOT have withdrawal permission.**
2. Put them in `.env` (never commit real values):

   ```bash
   ENVIRONMENT=demo
   TRADING_MODE=bybit_demo
   BYBIT_DEMO_API_KEY=...
   BYBIT_DEMO_API_SECRET=...
   BYBIT_DEMO_BASE_URL=https://api-demo.bybit.com   # default
   ```

3. Demo credentials are **separate** from mainnet keys: demo never uses mainnet
   keys and mainnet never uses demo keys. They are never logged and never returned
   by `/config` (only a boolean `has_demo_credentials`).

## Demo vs mainnet separation (safety)

- `BybitDemoExecutionClient.from_settings()` **refuses** a `mainnet` environment and
  uses only the demo base URL + demo credentials.
- Mainnet remains disabled by default and requires every hard gate (see
  [`safety.md`](safety.md)); demo execution does **not** satisfy or weaken those
  gates and needs no mainnet credentials.

## Order ownership — `CBOT_OPUS`

- All demo orders use client-order-IDs prefixed `CBOT_OPUS` (the idempotency key /
  Bybit `orderLinkId`).
- The bot **only** manages orders with this prefix. It **refuses** to place, cancel,
  or flatten foreign-prefix orders (`CBOT_CODEX`, `CBOT_CLAUDE`); reconciliation
  **flags** foreign orders and never manages them.

## Account-level position limitation

> **Bybit positions are account-level per symbol** and cannot be attributed to a
> client-order-ID prefix. Closing/flattening a position affects the **whole symbol
> position** on that account, regardless of which agent opened it. Therefore **clean
> A/B/C comparison requires separate Bybit demo accounts or subaccounts** (one per
> implementation). Same-account, same-symbol execution is unsafe for clean
> comparison.

## Running demo mode safely

- Place orders only through: **strategy → risk engine (final authority) → order
  intent → `DemoBroker`**. Strategies must not call Bybit directly.
- Emergency stop blocks new demo orders; emergency `flatten` cancels only
  Opus-owned open orders and submits reduce-only closes (account-level caveat above).
- Reconcile regularly to detect partial fills, unknown/missing orders, and position
  mismatches.

## What remains planned

- A long-running demo event loop (live polling/websocket order/fill updates) and
  full fill→trade lifecycle persistence — wired in later phases.
- Stop-loss/take-profit are passed to Bybit if provided; advanced conditional-order
  management and order timeouts are **planned**.
- A dedicated dashboard reconciliation route (demo orders/fills/positions already
  appear via the existing `/orders`, `/fills`, `/positions`, `/trades?mode=bybit_demo`).
