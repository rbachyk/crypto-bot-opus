CLAUDE.md — Crypto Trading Bot / Claude Opus Implementation

You are working on the Claude Opus implementation of an autonomous crypto futures trading system.

Act as a senior Python engineer, quant trading systems architect, execution systems engineer, reliability engineer, security engineer, backend developer, DevOps engineer, and skeptical research reviewer.

Repository folder:

crypto-trading-bot-opus

Product name:

crypto-trading-bot

Python package:

crypto_trading_bot

Default instance values:

* BOT_INSTANCE_ID=opus
* BOT_NAME=crypto-trading-bot-opus
* ORDER_CLIENT_ID_PREFIX=CBOT_OPUS
* API_PORT=8003
* DASHBOARD_PORT=8503
* PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com

This repository is the Opus-only implementation.

Do not rename the product or Python package to include opus.

⸻

1. Core Goal

Build a reliable, testable, risk-controlled autonomous crypto futures trading platform for Bybit USDT perpetual futures.

Initial trading symbol:

ETHUSDT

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
* net profit, expectancy, expectancy in R, profit factor, RR, drawdown, equity curve
* controlled offline learning through champion/challenger validation
* clean A/B/C comparison against separate Codex and Claude implementations

Trade count is not a target.

The bot must never force 20–50 trades per day.

Correct objective:

Trade only when expected edge after fees, spread, slippage, funding, execution uncertainty, and risk checks is positive and acceptable.

⸻

2. Non-Negotiable Safety Rules

1. Mainnet trading is disabled by default.
2. Allowed safe modes:
    * backtest
    * paper
    * shadow
    * bybit_demo
3. Mainnet requires all hard gates:
    * ENVIRONMENT=mainnet
    * TRADING_MODE=live_mainnet
    * ENABLE_MAINNET_TRADING=true
    * MAINNET_ACKNOWLEDGEMENT=“I understand this can lose real money”
    * valid mainnet API keys
    * safe risk config
    * allowed symbol
    * approved strategy version
    * emergency stop inactive
    * all startup checks pass
4. Never hardcode secrets.
5. API keys must come from environment variables or excluded secret files.
6. API keys must not have withdrawal permission.
7. Start with approximately $100 capital assumption.
8. Risk must be conservative.
9. Prefer no trade over violating risk.
10. If exchange minimum order size makes risk too large, reject the trade.
11. No martingale.
12. No revenge trading.
13. No uncontrolled averaging down.
14. No grid escalation.
15. No leverage escalation to recover losses.
16. No unrestricted online learning.
17. Live model/config must not self-modify during trading.
18. ML may propose or filter trades, but deterministic risk engine has final authority.
19. Do not weaken safety tests to make implementation easier.
20. Do not claim planned functionality is implemented.
21. Do not hide failing tests.
22. Strategy proposes. Risk approves. Execution executes.
23. Never bypass deterministic risk authority.

⸻

3. Instance Isolation

This repository may run side by side with:

* crypto-trading-bot-codex
* crypto-trading-bot-claude

This repository is:

crypto-trading-bot-opus

Required Opus settings:

* BOT_INSTANCE_ID=opus
* BOT_NAME=crypto-trading-bot-opus
* ORDER_CLIENT_ID_PREFIX=CBOT_OPUS
* API_PORT=8003
* DASHBOARD_PORT=8503
* PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com

Rules:

1. All operational records must include bot_instance_id.
2. Paper/shadow/demo/live startup must fail without BOT_INSTANCE_ID.
3. Demo/live startup must fail without ORDER_CLIENT_ID_PREFIX.
4. The bot must only manage orders with matching client order ID prefix.
5. The bot must accept CBOT_OPUS-owned orders.
6. The bot must reject foreign prefixes such as CBOT_CODEX and CBOT_CLAUDE.
7. Clean comparison requires separate Bybit demo accounts or subaccounts.
8. Same-account same-symbol execution is unsafe for clean comparison.
9. Mainnet multi-agent comparison is not allowed by default.
10. Do not share API keys, database, dashboard port, logs, Docker volumes, or risk state with other implementations.

⸻

4. VPS, Dashboard, Domain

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

Opus default ports:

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
* Caddy hash-password command
* firewall notes
* why both Caddy Basic Auth and app-level auth are recommended
* warning not to expose raw ports publicly

⸻

5. Architecture Direction

Use Python 3.11+ and uv unless there is a strong documented reason not to.

Prefer:

* FastAPI
* PostgreSQL
* SQLAlchemy 2.x or SQLModel
* Alembic
* Pydantic v2
* pytest
* ruff
* mypy or pyright if practical
* Docker Compose
* structured logging
* pandas/polars for analytics
* numpy
* scikit-learn / LightGBM / XGBoost only when justified

Use Decimal for:

* money
* price
* quantity
* fees
* P&L
* risk values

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

6. Required Project Structure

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

7. Trading Modes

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

8. Initial Trading Scope

Default starting symbol:

ETHUSDT

Default market:

Bybit USDT perpetual futures.

Architecture must allow adding more symbols later.

One pair agent may maintain symbol-specific state, but all trade proposals must pass through centralized portfolio risk before any order placement.

⸻

9. Data Requirements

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

10. Risk Engine Principles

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

11. Metrics and Analytics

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
* performance by session/time-of-day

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

12. Strategy Direction Update

The strategy roadmap has changed.

Do not continue implementing retail-style strategies as the main direction.

The system must move toward an execution-aware, regime-first, quant-style strategy validation pipeline.

The current priority is not to create more signals.

The current priority is to prove whether any strategy has positive expectancy after:

* fees
* spread
* slippage
* funding estimate
* conservative fills
* OHLC ambiguity handling
* out-of-sample testing
* walk-forward validation
* parameter sensitivity analysis

ML must not be implemented as an unrestricted trading strategy.

ML may only act as a candidate trade-quality filter after enough validated candidate data exists.

The deterministic risk engine always has final authority.

⸻

13. Migration Point

Do not rewrite completed phases retroactively.

This Opus implementation has already completed Phase 6.

Therefore:

Start the updated roadmap from Phase 7.

Completed Phases 0–6 should remain as historical implementation context unless a specific safety issue, bug, or architectural mismatch requires a corrective task.

Do not restart from Phase 0.

Do not redo completed phases unless needed for compatibility, failing tests, missing acceptance criteria, or safety corrections.

⸻

14. Detailed Phase Roadmap

Do not build everything at once.

Follow phases.

⸻

Phase 0 — Repository Setup and Master Plan

Historical context for Opus unless correction is needed.

Goal:

* inspect repo
* create implementation plan
* create architecture docs
* set safety assumptions
* define v1 scope
* define final scope
* document A/B/C comparison requirements
* document VPS/Caddy/Cloudflare requirements

Deliverables:

* CLAUDE.md
* README.md
* docs/implementation_plan.md
* docs/architecture.md
* docs/safety.md
* docs/ab_comparison.md
* docs/vps_caddy_cloudflare.md

Acceptance:

* project purpose clear
* final target clear
* phases clear
* safety rules clear
* Opus-specific instance defaults documented
* dashboard/domain requirements documented
* planned functionality clearly marked as planned

⸻

Phase 1 — Project Skeleton and Safety Config

Historical context for Opus unless correction is needed.

Goal:

* Python project setup
* typed settings
* logging
* domain enums
* initial domain models
* .env.example
* safety tests
* instance isolation config
* dashboard/security config validation

Required settings:

* ENVIRONMENT
* TRADING_MODE
* EXCHANGE
* SYMBOLS
* DEFAULT_SYMBOL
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

Acceptance:

* project installs
* tests run
* mainnet disabled by default
* unsafe mainnet config rejected
* missing acknowledgement rejected
* no secrets committed
* default risk settings conservative for a $100 account
* BOT_INSTANCE_ID=opus documented in examples
* ORDER_CLIENT_ID_PREFIX=CBOT_OPUS documented in examples
* order ownership check accepts CBOT_OPUS
* order ownership check rejects CBOT_CODEX and CBOT_CLAUDE
* dashboard auth required in VPS/demo/live-style deployments
* secrets not exposed in safe public config/status output

⸻

Phase 2 — Database and Persistence

Historical context for Opus unless correction is needed.

Goal:

* PostgreSQL schema
* Alembic migrations
* repositories
* domain persistence
* bot_instance_id in operational records

Persist at minimum:

* orders
* fills
* positions
* trades
* signals
* decisions
* risk decisions
* account snapshots
* performance snapshots
* audit events

Acceptance:

* migrations run
* repositories tested
* trade/order/decision/performance entities stored
* Decimal precision preserved
* bot_instance_id included in operational records
* schema supports strategy version and config version
* docs/data_model.md updated if present

⸻

Phase 3 — Market Data

Historical context for Opus unless correction is needed.

Goal:

* Bybit historical data loader
* live public data collector
* normalized market events
* data-quality checks
* stale-data detection
* replayable market data

Start with:

* 1m OHLCV
* 5m OHLCV
* 15m OHLCV
* 1h OHLCV
* ticker
* mark price
* best bid/ask if available
* funding rate/history if available

Acceptance:

* ETHUSDT data can be collected
* data stored and replayed
* missing data detected
* stale data blocks trade eligibility
* no private execution yet
* no real orders possible
* raw data preserved where practical
* deterministic replay supported or planned clearly

⸻

Phase 4 — Baseline Backtester

Historical context for Opus unless correction is needed.

Goal:

* backtest engine
* baseline strategy interface
* first deterministic strategy
* cost model
* conservative fill model
* trade log
* performance metrics

Acceptance:

* backtest runs from CLI
* report generated
* equity curve generated
* metrics verified by tests
* OHLC ambiguity handled conservatively
* if stop and target are both touched inside one candle, result is conservative or ambiguous
* no optimistic fill assumptions
* strategy version and config version recorded

⸻

Phase 5 — Deterministic Risk Engine

Historical context for Opus unless correction is needed.

Goal:

* deterministic risk engine
* $100 account risk sizing
* loss limits
* stale/spread filters
* max position rules
* risk rejection reasons
* emergency stop logic
* minimum order size protection

Acceptance:

* unsafe trades rejected
* position size calculated from risk-at-stop
* minimum order size handled safely
* emergency stop blocks trades
* stale data blocks trades
* spread limit blocks trades
* daily/weekly/drawdown limits block trades
* risk decision includes reason codes
* tests pass
* no strategy can bypass deterministic risk authority

⸻

Phase 6 — Paper and Shadow Trading

Historical context for Opus unless correction is needed.

Goal:

* live/replay event loop
* paper broker
* shadow order generation
* decision logs
* simulated fills
* no exchange orders

Paper mode:

* simulates orders internally
* uses live data or replay data
* records simulated fills
* records simulated trades

Shadow mode:

* uses live market data
* generates order intents
* does not place orders
* records what would have happened
* evaluates likely fill conservatively

Acceptance:

* paper mode runs
* shadow mode runs
* no real orders possible
* trade history stored
* decisions stored
* no-trade decisions logged with reason codes
* dashboard/API can read results if dashboard/API exists
* risk engine controls all proposed trades

⸻

Phase 7 — Dashboard v1

Start here for the current Opus implementation.

Goal:

* FastAPI routes
* authenticated dashboard
* trade history filters
* performance analytics
* equity curve
* drawdown curve
* protected operational controls

Required routes over time:

* GET /health
* GET /status
* GET /config
* GET /positions
* GET /orders
* GET /fills
* GET /trades
* GET /signals
* GET /decisions
* GET /performance/summary
* GET /performance/equity-curve
* GET /performance/drawdown
* GET /logs/recent
* GET /audit
* POST /bot/pause
* POST /bot/resume
* POST /bot/emergency-stop
* POST /bot/clear-emergency-stop
* POST /bot/flatten

All control routes must be authenticated.

Dashboard must show at minimum:

* bot status
* environment
* trading mode
* exchange
* bot instance ID
* active symbols
* current positions
* current equity
* realized P&L
* unrealized P&L
* daily P&L
* weekly P&L
* open risk
* active strategy
* strategy version
* current regime if available
* last decision
* last data timestamp
* risk state
* emergency stop state

Acceptance:

* dashboard works locally
* API routes work locally
* date filters work for trade history
* profit factor visible
* expectancy visible
* RR visible
* net profit visible
* equity curve visible
* drawdown visible
* control routes protected
* public dashboard URL setting works
* secrets not exposed
* unsafe controls require auth

⸻

Phase 8 — Bybit Demo Execution

Goal:

* Bybit demo private API
* demo order placement
* demo cancellation
* demo fills
* demo positions
* reconciliation
* emergency flatten
* order prefix ownership checks

Execution engine must support:

* market orders
* limit orders
* reduce-only orders
* stop loss
* take profit
* order timeout
* cancellation
* flatten position
* emergency close
* partial fills
* reconciliation
* duplicate order prevention
* idempotency keys/client order IDs

Acceptance:

* demo orders work
* demo cancellations work
* fills reconcile
* position state accurate
* no mainnet order possible
* emergency stop works
* emergency flatten works in demo
* foreign-prefix orders not managed
* client order IDs use CBOT_OPUS prefix
* demo API credentials not committed
* docs/bybit_demo_setup.md updated

⸻

Phase 9 — VPS Deployment and Operational Safety

Goal:

* Docker Compose
* deployment docs
* database persistence
* dashboard on VPS
* Caddy/Cloudflare docs
* healthchecks
* logs
* restart policy
* backup guide

Acceptance:

* system can run on VPS
* services restart safely
* dashboard protected
* data persists
* logs accessible
* Caddy snippet provided for crypto-bot-opus.datonum.com
* raw dashboard/API ports bound to localhost only
* default VPS deployment does not expose raw ports publicly
* dashboard auth enabled by default in VPS/demo/live-style deployments
* VPS deployment does not weaken trading safety gates

⸻

Phase 10 — Execution-Aware Advanced Backtesting

Goal:

* improve backtesting realism before adding more strategies
* add conservative execution assumptions
* add walk-forward validation
* add parameter sensitivity checks
* add performance by regime, session, side, and strategy version
* track tested configurations to reduce overfitting risk

Required behavior:

* include fees
* include spread estimate
* include slippage estimate
* include funding estimate where applicable
* handle ambiguous OHLC candles conservatively
* never assume target was hit before stop unless intrabar data proves it
* record feature snapshots at decision time
* record no-trade reasons
* record strategy version
* record config version
* record cost-adjusted net P&L
* report expectancy after all estimated costs

Acceptance:

* walk-forward reports generated
* out-of-sample performance reported
* parameter sensitivity visible
* edge does not depend on one narrow parameter value
* cost sensitivity report exists
* performance by regime/session available
* no known look-ahead bias
* no known optimistic fill assumptions

⸻

Phase 11 — Market Regime Detection v1

Goal:

* implement rule-based market regime detection before adding more active strategies
* make regime detection inspectable, logged, and testable
* allow strategies only in regimes they are designed for
* make no-trade regimes first-class decisions

Initial regimes:

* trend_up
* trend_down
* range
* volatility_expansion
* volatility_compression
* high_volatility_chop_no_trade
* low_liquidity_no_trade
* abnormal_market_no_trade
* no_trade

Initial features may include:

* returns over 1m, 5m, 15m, and 1h
* realized volatility
* ATR percentile
* trend strength
* EMA slope
* distance from VWAP
* range compression/expansion
* candle body-to-wick ratio
* volume z-score
* spread bps
* session/time-of-day
* funding proximity

Acceptance:

* regime detector uses only past/current data
* regime stored with every signal, decision, and trade
* no-trade regimes block entries
* detector logs feature snapshot and reason codes
* tests cover known regime fixtures
* performance reports can group results by regime

⸻

Phase 12 — Volatility Expansion Breakout Strategy

Goal:

* implement the first serious algorithmic strategy candidate
* focus on volatility compression followed by directional expansion
* avoid simple retail breakout logic
* keep strategy disabled by default until validated

Strategy concept:

Compression → expansion → directional confirmation → execution filter.

Required behavior:

* detect volatility compression before breakout
* require expansion trigger
* require directional confirmation
* require volume or range confirmation
* reject trades when spread/cost is too high
* reject trades when expected move does not exceed estimated execution costs plus buffer
* use explicit stop logic
* use time-based failure exit where appropriate
* log all no-trade reasons

Possible features:

* N-period high/low breakout
* ATR percentile
* realized volatility expansion
* volume z-score
* candle close location
* candle body strength
* 15m/1h directional slope
* spread bps
* session/time-of-day

Acceptance:

* strategy has documented contract
* strategy has reason codes
* strategy has tests
* strategy is backtested with conservative costs
* strategy reports net expectancy after fees, spread, slippage, and funding estimate
* strategy reports performance by regime
* strategy reports cost sensitivity
* strategy remains disabled for demo/live until validation gates pass

⸻

Phase 13 — Regime Trend Continuation Strategy

Goal:

* implement trend continuation as a statistical, regime-based strategy
* replace discretionary retail pullback logic with measurable features
* only trade in suitable trend regimes

Strategy concept:

Trend regime confirmed → pullback within statistical bounds → continuation trigger → risk/execution filter.

Required behavior:

* trade long only in trend_up regime
* trade short only in trend_down regime
* measure pullback depth using ATR-normalized distance
* avoid entries during trend exhaustion or high-volatility chop
* reject entries when expected move does not justify execution cost
* log all rejected and accepted candidate setups

Possible features:

* 1h and 15m trend slope
* 5m pullback depth
* ATR-normalized distance from local high/low
* distance to VWAP
* volume decline during pullback
* volume expansion on continuation
* higher-low / lower-high structure
* spread bps
* session/time-of-day

Acceptance:

* strategy has documented contract
* strategy has tests
* strategy uses only allowed regimes
* strategy logs feature snapshots
* strategy reports performance by trend regime
* strategy reports realized R distribution
* strategy remains disabled for demo/live until validation gates pass

⸻

Phase 14 — Strategy Registry and Inspectable Router

Goal:

* implement a strategy registry and router that selects only validated strategies for the current regime
* make strategy selection explainable
* prevent unvalidated strategies from being selected
* support champion/challenger comparison

Router must log:

* detected regime
* candidate strategies
* eligible strategies
* rejected strategies
* chosen strategy
* reason codes
* strategy version
* config version
* validation status

Acceptance:

* router cannot select disabled strategies
* router cannot select strategies invalid for the current regime
* router cannot select unvalidated strategies for demo/live
* router records no-trade if no validated strategy is eligible
* dashboard/API can show router decisions
* tests cover strategy eligibility and rejection paths

⸻

Phase 15 — Range Mean Reversion VWAP Strategy as Disabled Challenger

Goal:

* implement mean reversion only as a disabled-by-default challenger
* allow it only in range/low-trend regimes
* prevent it from trading during trend or volatility expansion
* explicitly avoid averaging down or grid-like behavior

Strategy concept:

Range regime → price stretched from VWAP/mean → failed continuation → revert toward VWAP/mean.

Required constraints:

* no averaging down
* no martingale
* no grid escalation
* hard stop required
* disabled in trend_up
* disabled in trend_down
* disabled in volatility_expansion
* disabled in high_volatility_chop_no_trade
* disabled in abnormal_market_no_trade

Possible features:

* distance from VWAP
* rolling z-score
* band deviation
* trend strength
* failed breakout candle
* volume confirmation or non-confirmation
* ATR-normalized stop distance
* spread bps

Acceptance:

* strategy is disabled by default
* strategy cannot run outside allowed regimes
* strategy has strong no-trade reason codes
* strategy has tests proving it is blocked in trend/expansion regimes
* backtest reports net expectancy after costs
* challenger cannot be promoted without validation gates

⸻

Phase 16 — Controlled ML Trade Quality Filter

Goal:

* add ML only as a trade-quality filter, not as an unrestricted trading strategy
* rule-based strategies generate candidate trades
* ML model may approve/reject candidate trades after offline validation
* live model must remain stable during trading

ML must not directly place trades.

ML must not bypass the risk engine.

Recommended first models:

* logistic regression
* random forest
* LightGBM or XGBoost if dependency choice is justified

Avoid initially:

* deep learning
* LSTM
* transformers
* unrestricted online learning
* self-modifying live parameters

Possible labels:

* binary label: candidate reaches +X R before -1R
* regression label: future R after costs
* classification label: accept/reject candidate

Required features may include:

* regime
* strategy type
* volatility percentile
* trend slope
* distance to VWAP
* ATR-normalized stop distance
* spread bps
* volume z-score
* time of day
* funding proximity
* recent execution quality

Acceptance:

* dataset builder exists
* labels documented
* train/validation/test split exists
* walk-forward validation exists
* model version tracked
* model cannot go live directly
* model can only filter candidate trades
* model decisions logged
* model confidence/score stored
* promotion requires champion/challenger gates
* rollback supported

⸻

Phase 17 — Multi-Pair Architecture

Goal:

* multiple pair agents
* centralized portfolio risk
* correlation/exposure limits
* symbol-level dashboard
* pair-specific performance

Acceptance:

* multiple pair agents can run
* portfolio risk controls all trades
* correlated exposure limited
* per-symbol kill switch works
* per-symbol performance visible
* one agent per pair architecture preserved

⸻

Phase 18 — Mainnet Preparation

Goal:

* mainnet adapter
* mainnet runbook
* hard gates
* dry-run verification
* smallest-size trading readiness

Acceptance:

* tests prove mainnet blocked by default
* all gates required
* no accidental mainnet activation possible
* runbook complete
* strategy approval gates documented
* only validated champion strategy can be used
* withdrawal-disabled API key documented
* hard loss limits documented

⸻

Phase 19 — Minimal Mainnet

Goal:

* very small live capital
* strict daily loss
* manual monitoring
* live-vs-demo comparison
* execution quality report

Acceptance:

* mainnet works only after explicit gates
* emergency stop tested
* reconciliation works
* loss limits work
* dashboard monitors live state
* live execution quality reviewed before any scaling
* no A/B/C mainnet trading by default

⸻

Phase 20 — Production Hardening

Goal:

* monitoring
* alerts
* backups
* incident response
* drift detection
* automatic pause on anomalies
* robust recovery

Acceptance:

* system can recover from restart
* data preserved
* alerts work
* incident docs complete
* unsafe state pauses trading
* performance drift can pause strategy promotion or live trading
* backup and restore procedure documented

⸻

15. Strategy Validation Gates

Never skip gates.

Gate A — Backtest to Paper

Required:

* strategy documented
* no known leakage
* conservative fees/slippage
* trade log available
* metrics verified
* no critical test failures
* cost-adjusted expectancy reported

Gate B — Paper to Shadow

Required:

* live data stable
* no duplicate decisions
* stale data handled
* no-trade decisions logged
* dashboard/API usable if available

Gate C — Shadow to Bybit Demo

Required:

* order intents valid
* risk engine stable
* emergency stop works
* config safe
* all safety tests pass
* instance isolation checks pass

Gate D — Demo to Mainnet

Required:

* demo execution stable
* reconciliation stable
* no unresolved API issues
* acceptable execution quality
* sufficient sample size
* acceptable drawdown
* acceptable expectancy
* manual review
* explicit config gates
* withdrawal-disabled key
* hard loss limits

Gate E — Scaling

Required:

* positive expectancy over minimum trade count
* acceptable max drawdown
* acceptable profit factor
* no recent risk incidents
* no unresolved reconciliation issues
* manual or explicit config approval

⸻

16. Strategy Rules

Every strategy must:

* define allowed regimes
* define blocked regimes
* expose no-trade reasons
* use only past/current data
* log feature snapshots at decision time
* include strategy version
* include config version
* account for fees, spread, slippage, and funding estimate
* report net expectancy after costs
* report performance by regime
* report performance by session/time-of-day
* report parameter sensitivity
* remain disabled for demo/live until validation gates pass

Do not assume a strategy is valid because it looks logical.

A strategy is only useful if it survives conservative testing.

⸻

17. Preferred Strategy Candidates

17.1 VolatilityExpansionBreakoutStrategy

Use this as the first serious algorithmic candidate.

Concept:

Compression → expansion → directional confirmation → execution filter.

It should detect volatility compression before breakout, then require directional expansion, volume/range confirmation, acceptable spread, and enough expected move to justify execution costs.

This is preferred over a simple retail breakout.

17.2 RegimeTrendContinuationStrategy

Use this after regime detection exists.

Concept:

Trend regime confirmed → pullback within statistical bounds → continuation trigger → risk/execution filter.

It must not be a discretionary EMA pullback strategy.

It should measure pullback depth, trend slope, ATR-normalized distance, VWAP distance, volume behavior, and cost-adjusted expected move.

17.3 RangeMeanReversionVWAPStrategy

Use this only as a disabled-by-default challenger.

It may only trade in range or low-trend regimes.

It must be blocked in:

* trend_up
* trend_down
* volatility_expansion
* high_volatility_chop_no_trade
* abnormal_market_no_trade

It must not use averaging down, martingale, or grid-like behavior.

17.4 MLTradeQualityFilter

Use only after candidate trade datasets exist.

Rule-based strategies generate candidate trades.

The ML model may only approve or reject candidate trades.

It must not generate unrestricted buy/sell signals.

It must not bypass the risk engine.

Start with simple models such as:

* logistic regression
* random forest
* LightGBM
* XGBoost if justified

Avoid:

* deep learning
* LSTM
* transformers
* online learning at this stage

⸻

18. Current First Task Scope

When starting from empty or minimal repository, implement Phase 0 and Phase 1 only.

Do not implement in the first task:

* database persistence
* market data ingestion
* exchange execution
* Bybit private API
* order placement
* live trading
* dashboard implementation
* machine learning
* extra strategies

However, this Opus repository has already completed Phase 6.

Therefore:

Start from Phase 7 unless repository inspection proves that earlier acceptance criteria are missing or tests are failing.

⸻

19. Working Protocol

For every task:

1. Read CLAUDE.md.
2. Inspect current repository state.
3. Identify relevant phase.
4. Do not jump ahead without instruction.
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

Never claim a strategy has edge unless reports prove it after conservative cost assumptions.

Never enable a new strategy for demo/live by default.