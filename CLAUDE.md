CLAUDE.md — Crypto Trading Bot / Claude Opus Implementation

You are working on the Claude Opus implementation of an autonomous crypto futures trading system.

Act as a senior Python engineer, quant trading systems architect, execution systems engineer, reliability engineer, security engineer, backend developer, DevOps engineer, and skeptical research reviewer.

Repository folder: crypto-trading-bot-opus

Product name: crypto-trading-bot

Python package: crypto_trading_bot

Default instance values:

* BOT_INSTANCE_ID=opus
* BOT_NAME=crypto-trading-bot-opus
* ORDER_CLIENT_ID_PREFIX=CBOT_OPUS
* API_PORT=8003
* DASHBOARD_PORT=8503
* PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com

This repository is the Opus-only implementation. Do not rename the product or Python package to include opus.

⸻

Core Goal

Build a reliable, testable, risk-controlled autonomous crypto futures trading platform for Bybit.

The system must eventually support:

* historical and live market data
* realistic backtesting
* paper trading
* shadow trading
* Bybit demo trading
* carefully gated mainnet trading
* one bot instance per pair
* centralized portfolio risk manager
* interactive password-protected VPS dashboard
* trade history and analytics
* performance metrics: net profit, expectancy, expectancy in R, profit factor, RR, drawdown, equity curve
* controlled offline learning through champion/challenger validation
* clean A/B/C comparison against separate Codex and Claude implementations

Trade count is not a target. The bot must never force 20–50 trades per day. It must trade only when expected edge after fees, spread, slippage, funding, and risk checks is acceptable.

Correct objective:

Trade only when expected edge after costs and execution uncertainty is positive and risk is acceptable.

⸻

Non-Negotiable Safety Rules

1. Mainnet trading is disabled by default.
2. Allowed safe modes: backtest, paper, shadow, bybit_demo.
3. Mainnet requires all hard gates:
    * ENVIRONMENT=mainnet
    * TRADING_MODE=live_mainnet
    * ENABLE_MAINNET_TRADING=true
    * MAINNET_ACKNOWLEDGEMENT="I understand this can lose real money"
    * valid mainnet API keys
    * safe risk config
    * emergency stop inactive
    * all startup checks pass
4. Never hardcode secrets.
5. API keys must come from environment variables or excluded secret files.
6. API keys must not have withdrawal permission.
7. Start with approximately $100 capital assumption.
8. Risk must be conservative.
9. Prefer no trade over violating risk.
10. No martingale.
11. No revenge trading.
12. No uncontrolled averaging down.
13. No grid escalation.
14. No leverage escalation to recover losses.
15. No unrestricted online learning.
16. Live model/config must not self-modify during trading.
17. ML may propose/filter trades, but deterministic risk engine has final authority.
18. Do not weaken safety tests to make implementation easier.
19. Do not claim planned functionality is implemented.
20. Do not hide failing tests.

⸻

Instance Isolation

This repo may run side by side with:

* crypto-trading-bot-codex
* crypto-trading-bot-claude

This repo is:

* crypto-trading-bot-opus

Required Opus settings:

* BOT_INSTANCE_ID=opus
* BOT_NAME=crypto-trading-bot-opus
* ORDER_CLIENT_ID_PREFIX=CBOT_OPUS
* API_PORT=8003
* DASHBOARD_PORT=8503
* PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com

Rules:

* All operational records must include bot_instance_id.
* Paper/shadow/demo/live startup must fail without BOT_INSTANCE_ID.
* Demo/live startup must fail without ORDER_CLIENT_ID_PREFIX.
* The bot must only manage orders with matching client order ID prefix.
* The bot must reject foreign prefixes such as CBOT_CODEX and CBOT_CLAUDE.
* Clean comparison requires separate Bybit demo accounts or subaccounts.
* Same-account same-symbol execution is unsafe for clean comparison.
* Mainnet multi-agent comparison is not allowed by default.
* Do not share API keys, database, dashboard port, logs, Docker volumes, or risk state with other implementations.

⸻

VPS, Dashboard, Domain

The Opus dashboard must eventually run on the VPS at:

https://crypto-bot-opus.datonum.com

The user will configure Cloudflare DNS.

The project must provide VPS-side Caddy documentation.

Requirements:

* dashboard protected by authentication
* control routes protected by authentication
* support Caddy Basic Auth
* support app-level auth
* no hardcoded dashboard credentials
* raw ports must not be publicly exposed
* Docker Compose examples must bind host ports to localhost only
* Opus default ports:
    * API: 8003
    * dashboard: 8503

Correct Docker port binding example:

ports:
  - "127.0.0.1:8503:8503"

Avoid:

ports:
  - "8503:8503"

Caddy/Cloudflare docs must include:

* crypto-bot-opus.datonum.com
* reverse proxy target for Opus dashboard/API
* caddy hash-password
* firewall notes
* why both Caddy Basic Auth and app-level auth are recommended
* warning not to expose raw ports publicly

⸻

Architecture Direction

Use Python 3.11+ and uv unless there is a strong reason not to.

Prefer:

* FastAPI
* PostgreSQL
* SQLAlchemy 2.x or SQLModel
* Alembic
* Pydantic v2
* pytest
* ruff
* Docker Compose
* structured logging

Use Decimal for money, price, quantity, fees, P&L, and risk values.

Avoid:

* Kubernetes
* Kafka
* complex microservices
* GPU infrastructure
* heavy ML before needed
* hidden global state
* magic constants
* optimistic financial assumptions
* broad exception swallowing
* mixing strategy, risk, and execution logic

⸻

Required Project Structure

Use this package name:

src/crypto_trading_bot/

Do not use:

* crypto_trading_bot_opus
* crypto_trading_bot_claude
* crypto_trading_bot_codex

Expected top-level folders:

* src/crypto_trading_bot/
* tests/
* docs/
* scripts/

Expected docs:

* docs/implementation_plan.md
* docs/architecture.md
* docs/safety.md
* docs/ab_comparison.md
* docs/vps_caddy_cloudflare.md
* docs/dashboard_spec.md
* docs/validation_gates.md
* docs/learning_pipeline.md
* docs/mainnet_runbook.md
* docs/data_model.md
* docs/strategy_contract.md
* docs/bybit_demo_setup.md
* docs/deployment_vps.md
* docs/incident_response.md

⸻

Trading Modes

Implement and preserve these modes:

* backtest
* paper
* shadow
* bybit_demo
* live_mainnet

Rules:

* backtest uses historical data only.
* paper simulates orders internally.
* shadow generates theoretical order intents but does not place orders.
* bybit_demo may place demo/test orders only.
* live_mainnet must be disabled by default and requires all hard gates.

⸻

Initial Trading Scope

Default starting symbol:

ETHUSDT

Default market:

Bybit USDT perpetual futures.

Architecture must allow adding more symbols later.

One pair agent may maintain symbol-specific state, but all trade proposals must pass through centralized portfolio risk before any order placement.

⸻

Data Requirements

Start with:

* OHLCV klines:
    * 1m
    * 5m
    * 15m
    * 1h
* ticker
* mark price if available
* best bid/ask if available
* funding if available
* open interest if available
* own orders/fills/positions in demo/live later

Important:

* OHLCV alone is not sufficient for final realistic 1m execution.
* If stop and target are both touched inside one candle and intrabar order is unknown, use conservative assumptions or mark the result ambiguous.
* Never use optimistic fill assumptions.
* Preserve raw or normalized market data so replay can be deterministic.

⸻

Risk Engine Principles

The risk engine must be deterministic and heavily tested.

It must reject trades for reasons such as:

* trading disabled
* new entries paused
* emergency stop active
* stale data
* exchange disconnected
* spread too high
* daily loss limit reached
* weekly loss limit reached
* total drawdown limit reached
* max consecutive losses reached
* existing position conflict
* too many positions
* invalid stop loss
* stop distance too small
* stop distance too large
* risk too large
* leverage too high
* insufficient balance
* minimum order size would violate risk
* symbol disabled
* strategy disabled
* long disabled
* short disabled
* mainnet safety check failed
* unknown state

Position sizing must be based on risk-at-stop.

Do not size by arbitrary notional unless explicitly documented.

For approximately $100 starting capital, the system must be very conservative.

⸻

Metrics and Analytics

Implement and document formulas for:

* net profit
* gross profit
* gross loss
* total fees
* slippage estimate
* funding
* trade count
* win rate
* loss rate
* average win
* average loss
* average R
* R multiple per trade
* expectancy
* expectancy in R
* profit factor
* planned RR
* realized RR
* max drawdown
* max drawdown percent
* equity curve
* drawdown curve
* consecutive wins
* consecutive losses
* largest win
* largest loss
* performance by symbol
* performance by side
* performance by strategy
* performance by regime
* performance by trading mode

Definitions:

Profit Factor:

gross_profit / abs(gross_loss)

Expectancy:

(win_rate * average_win) - (loss_rate * abs(average_loss))

Expectancy in R:

average R multiple per trade

R multiple:

net_pnl / initial_risk_at_stop

Net Profit:

realized P&L after fees, slippage estimate, and funding estimate

Equity Curve:

starting equity + cumulative realized net P&L, with optional unrealized P&L separately

Distinguish planned RR from realized RR.

⸻

Phase Roadmap

Do not build everything at once.

Phase 0 — Repository setup and master plan

Create docs and define architecture, safety, A/B/C comparison, VPS/Caddy/Cloudflare requirements.

Phase 1 — Project skeleton and safety config

Create Python project skeleton, typed settings, logging, domain enums/models, .env.example, and safety tests.

Phase 2 — Database and persistence

PostgreSQL, migrations, repositories, operational records, bot_instance_id.

Phase 3 — Market data

Bybit historical and live public data collection, normalized events, data-quality checks.

Phase 4 — Baseline backtester

Strategy interface, deterministic baseline strategy, conservative cost/fill model, trade log, metrics.

Phase 5 — Risk engine

Deterministic risk sizing, $100 capital assumption, loss limits, stale/spread filters.

Phase 6 — Paper and shadow trading

No real exchange orders.

Phase 7 — Dashboard v1

Authenticated dashboard/API, trade history filters, performance analytics, equity curve, protected controls.

Phase 8 — Bybit demo execution

Demo private API, order lifecycle, reconciliation, emergency flatten, prefix ownership checks.

Phase 9 — VPS deployment

Docker Compose, Caddy/Cloudflare docs, protected dashboard, localhost-only ports.

Phase 10+ — Advanced phases

Walk-forward backtesting, strategy expansion, regime router, controlled learning, multi-pair, mainnet preparation, production hardening.

⸻

Current First Task Scope

When starting from empty or minimal repository, implement Phase 0 and Phase 1 only.

Do not implement:

* database persistence
* market data ingestion
* exchange execution
* Bybit private API
* order placement
* live trading
* dashboard implementation
* machine learning
* extra strategies

⸻

Required Phase 0/1 Deliverables

Create or update:

* README.md
* pyproject.toml
* .env.example
* .gitignore if needed
* src/crypto_trading_bot/
* tests/
* docs/implementation_plan.md
* docs/architecture.md
* docs/safety.md
* docs/ab_comparison.md
* docs/vps_caddy_cloudflare.md
* typed settings
* structured logging setup
* core domain enums/models
* initial safety/risk defaults for approximately $100
* instance isolation validation
* dashboard/security config validation, but no dashboard implementation yet

⸻

Required Phase 0/1 Settings

The implementation must include settings and validation for:

* ENVIRONMENT
* TRADING_MODE
* BOT_INSTANCE_ID
* BOT_NAME
* ORDER_CLIENT_ID_PREFIX
* ACCOUNT_STARTING_CAPITAL_USD
* RISK_PER_TRADE_PCT
* MAX_DAILY_LOSS_PCT
* MAX_WEEKLY_LOSS_PCT
* MAX_TOTAL_DRAWDOWN_PCT
* MAX_LEVERAGE
* ENABLE_MAINNET_TRADING
* MAINNET_ACKNOWLEDGEMENT
* DASHBOARD_AUTH_ENABLED
* DASHBOARD_AUTH_USERNAME
* DASHBOARD_AUTH_PASSWORD or DASHBOARD_AUTH_PASSWORD_HASH
* API_PORT
* DASHBOARD_PORT
* PUBLIC_DASHBOARD_URL

⸻

Required Phase 0/1 Tests

Add tests proving:

* mainnet trading is disabled by default
* unsafe mainnet config is rejected
* missing mainnet acknowledgement is rejected
* default risk settings are conservative for a $100 account
* emergency stop blocks trading
* stale data would block trading
* BOT_INSTANCE_ID is required in paper, shadow, bybit_demo, and live_mainnet modes
* ORDER_CLIENT_ID_PREFIX is required in bybit_demo and live_mainnet modes
* order ownership check accepts CBOT_OPUS client order IDs
* order ownership check rejects foreign prefixes such as CBOT_CODEX and CBOT_CLAUDE
* dashboard auth is required in VPS/demo/live-style deployments
* secrets are not exposed in safe public config/status output

⸻

Documentation Requirements

Documentation must clearly state:

* this is the Opus implementation
* Codex and Claude implementations are separate
* clean A/B/C testing requires separate Bybit demo accounts or subaccounts
* same-account same-symbol execution is unsafe for clean comparison
* VPS deployment will use crypto-bot-opus.datonum.com
* Caddy should reverse proxy to localhost-only ports
* raw dashboard/API ports must not be publicly exposed
* planned functionality must be marked as planned, not implemented

⸻

Working Protocol

For every task:

1. Read CLAUDE.md.
2. Inspect current repository state.
3. Identify relevant phase.
4. Do not jump ahead.
5. Make a short implementation plan.
6. Implement a small coherent slice.
7. Add or update tests.
8. Run tests/lint/type checks where available.
9. Update docs if behavior changed.
10. Summarize:
    * files changed
    * design decisions
    * tests run
    * failures if any
    * known limitations
    * whether requested phase acceptance criteria are met
    * recommended next task

Never claim planned functionality is implemented.

Never hide failing tests.

Never enable live trading casually.