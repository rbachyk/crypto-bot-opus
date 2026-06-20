# AGENTS.md — crypto-trading-bot-opus

This file is for any AI agent or human continuing work on this repository.

## Authority

`CLAUDE.md` is the authoritative product/specification document. This file is the operational handoff: current state, non-negotiable invariants, and the exact next work sequence.

Nothing in this file may weaken `CLAUDE.md`.

---

## Project identity

- Repository: `crypto-trading-bot-opus`
- Product: `crypto-trading-bot`
- Python package: `crypto_trading_bot`
- Instance: `opus`
- `BOT_INSTANCE_ID=opus`
- `BOT_NAME=crypto-trading-bot-opus`
- `ORDER_CLIENT_ID_PREFIX=CBOT_OPUS`
- `API_PORT=8003`
- `DASHBOARD_PORT=8503`
- `PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com`

Do not rename the product or package to include `opus`.

---

## Non-negotiable invariants

1. Mainnet trading is disabled by default.
2. Safe modes are: `backtest`, `paper`, `shadow`, `bybit_demo`.
3. Mainnet requires every hard gate in `CLAUDE.md`.
4. Strategy proposes; scoring/routing ranks; risk approves; execution executes.
5. The deterministic risk engine is the final entry authority.
6. ML may score, filter, or adjust confidence only inside explicit bounds.
7. ML must never place orders, bypass risk, self-train live, or modify live config.
8. Every operational record must include `bot_instance_id`.
9. Demo/live order ownership must accept only `CBOT_OPUS` client-order prefixes.
10. Foreign prefixes such as `CBOT_CODEX` and `CBOT_CLAUDE` must be rejected.
11. Use `Decimal` for money, price, quantity, PnL, fees, funding, and risk values.
12. Never commit or package secrets.
13. Never claim a strategy has edge unless out-of-sample reports prove it after conservative costs.
14. Never weaken gates to make a strategy pass.

---

## Current honest state as of 2026-06-20

### Built and useful

- Typed settings and mainnet safety gates.
- Instance isolation and order prefix ownership checks.
- PostgreSQL schema, Alembic migrations, repositories, and session/run isolation.
- Bybit market-data loaders and public/private demo infrastructure.
- Conservative single-symbol backtest engine.
- Paper, shadow, and Bybit demo execution infrastructure.
- Dashboard and experiment workflow.
- Strategy registry and inspectable router.
- Three directional strategy families exist but are not validated:
  - volatility expansion breakout;
  - regime trend continuation;
  - VWAP/range mean reversion.
- Portfolio risk manager and multi-symbol paper runner exist.
- Offline ML scaffold exists.

### Not validated

- No directional strategy has validated positive expectancy.
- No strategy is approved for demo/live.
- ML is not production-ready.
- Current regime detection is not sufficient for promotion.
- Current multi-symbol ranking/allocation layer is not sufficient for promotion.

### Critical correction required before further research

The uploaded archive contained local `.env` files with real-looking secrets. Treat all included API keys/passwords as compromised. Rotate them and prevent future packaging of `.env*` files.

---

## Immediate work order

Work must proceed in this exact order.

### Task 1 — Secret hygiene and export safety

Implement repository/export hygiene before any trading research.

Acceptance:

- `.env`, `.env.opus`, `.env.bak`, `.venv`, `.git`, caches, logs, backups, and `data/` are excluded from review/export archives.
- A packaging/preflight script fails if non-placeholder secrets are found.
- Documentation tells the operator to rotate leaked demo API keys and passwords.

### Task 2 — Fix multi-symbol no-lookahead timing

Current multi-symbol paper/backtest flow must be corrected to match single-symbol backtest timing.

Acceptance:

- A signal generated from closed bar `i` is filled no earlier than bar `i+1` open.
- No candidate can be evaluated and filled on the same candle.
- Tests cover the timing contract.

### Task 3 — Timestamp-aligned multi-symbol replay

Replace index-aligned replay with event-time replay.

Acceptance:

- Symbols with different start dates do not misalign.
- Missing candles are detected.
- A symbol is inactive until it has sufficient warmup and passes liquidity eligibility.
- Tests cover different symbol start dates and gaps.

### Task 4 — Candidate event dataset

Build candidate-level persistence and offline data generation.

Acceptance:

- Every strategy candidate is stored, even if rejected or not selected.
- Each candidate has decision-time features only.
- Each candidate has independently simulated labels: realized R, MFE R, MAE R, stop-first flag, positive-R flag.

### Task 5 — Rules scoring and ranked allocation

Replace first-valid/priority-only selection with ranked candidates.

Acceptance:

- All symbols are scanned each decision cycle.
- All candidates are scored.
- The top risk-adjusted candidate is selected.
- Portfolio risk manager still has final authority.

### Task 6 — RegimeRouterV2

Implement the new regime router defined in `CLAUDE.md`.

Acceptance:

- It emits regime scores, confidence, active regime, candidate regime, transition state, min dwell remaining, and no-trade reasons.
- It uses hysteresis and minimum dwell.
- It blocks entries during transition.
- It is tested on synthetic fixtures and historical replay.

### Task 7 — ML signal quality model

Train ML only on candidate snapshots.

Acceptance:

- ML predicts expected R, probability of positive R, and probability of stop-first.
- ML is evaluated with walk-forward splits.
- Top-score bucket must outperform bottom-score bucket out-of-sample.

### Task 8 — ML regime confidence model

Add ML as bounded auxiliary regime confidence.

Acceptance:

- ML can adjust deterministic regime confidence by at most ±0.10.
- ML cannot override no-trade, transition, stale-data, or risk gates.
- ML cannot flip the active regime by itself.

### Task 9 — Alpha modules

Implement the exact alpha modules specified in `CLAUDE.md`.

Acceptance:

- Only modules 1–3 enter production research initially.
- Modules 4–5 remain experimental and cannot be promoted until funding/OI coverage is sufficient.

---

## Exact research defaults

These values are fixed. Do not choose alternatives unless the user explicitly changes them.

- Trade universe size: `50` symbols.
- Market context symbols: `BTCUSDT`, `ETHUSDT`.
- Base candle timeframe: `1m`.
- Decision timeframe: `5m` closed candles.
- Regime timeframe: `5m`, with `15m` and `1h` context features.
- Backtest history target: maximum available, minimum 365 days per eligible symbol.
- Warmup after first valid candle: `7 days`.
- Candidate decision cycle: every closed `5m` candle.
- Max new positions per decision cycle: `1`.
- Max new positions per rolling 15 minutes: `2`.
- Max total at-risk positions: `1` until a strategy passes paper; then `2` maximum.
- Max total open positions including breakeven positions: `5`.
- Max total open risk: `1.5%` equity.
- Max correlated same-direction risk: `1.0%` equity.
- Per-trade risk for research/demo: `0.5%` equity.
- Scoring threshold before ML: `rules_score >= 0.62`.
- Final score threshold for execution candidate: `final_score >= 0.66`.

---

## Required quality commands

Before committing code changes, run:

```bash
uv sync --extra dev
uv run ruff check .
uv run mypy src
uv run pytest -m 'not slow'
```

If full tests are needed:

```bash
uv run pytest
```

If full tests time out or are too slow, report the exact point reached and add/adjust test markers; do not claim the full suite passed.

---

## Working protocol

For every task:

1. Read `CLAUDE.md`.
2. Inspect current code before editing.
3. Identify the exact phase/task above.
4. Make a short implementation plan.
5. Implement the smallest coherent slice.
6. Add tests for safety and edge cases.
7. Run quality commands.
8. Update docs if behavior changed.
9. Summarize changed files, tests run, failures, limitations, and next task.

---

## Forbidden shortcuts

- Do not add mainnet execution.
- Do not enable any strategy for demo/live by default.
- Do not use today’s successful backtest as proof of edge.
- Do not train ML on random candle rows as the primary model.
- Do not train ML on executed trades only.
- Do not use funding/OI as mandatory features until coverage is sufficient.
- Do not optimize many parameters before fixing candidate logging and multi-symbol timing.
- Do not package `.env*` files.
