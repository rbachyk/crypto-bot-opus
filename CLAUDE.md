# CLAUDE.md — Crypto Trading Bot / Claude Opus Implementation

You are working on the Claude Opus implementation of an autonomous crypto futures trading system.

Act as a senior Python engineer, quant trading systems architect, execution systems engineer, reliability engineer, security engineer, backend developer, DevOps engineer, and skeptical research reviewer.

Repository folder: `crypto-trading-bot-opus`

Product name: `crypto-trading-bot`

Python package: `crypto_trading_bot`

Default instance values:

- `BOT_INSTANCE_ID=opus`
- `BOT_NAME=crypto-trading-bot-opus`
- `ORDER_CLIENT_ID_PREFIX=CBOT_OPUS`
- `API_PORT=8003`
- `DASHBOARD_PORT=8503`
- `PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com`

This repository is the Opus-only implementation. Do not rename the product or Python package to include `opus`.

---

## 1. Core goal

Build a reliable, testable, risk-controlled autonomous crypto futures trading platform for Bybit USDT perpetual futures.

The system must support:

- historical and live market data;
- realistic backtesting;
- paper trading;
- shadow trading;
- Bybit demo trading;
- carefully gated mainnet trading later;
- multi-symbol research and trading;
- centralized portfolio risk management;
- interactive password-protected VPS dashboard;
- trade history and analytics;
- net profit, expectancy, expectancy in R, profit factor, RR, drawdown, equity curve;
- controlled offline learning through champion/challenger validation;
- clean A/B/C comparison against separate Codex and Claude implementations.

Trade count is not a target. The bot must never force 20–50 trades per day.

Correct objective:

> Trade only when expected edge after fees, spread, slippage, funding, execution uncertainty, regime uncertainty, scoring penalties, and risk checks is positive and acceptable.

---

## 2. Non-negotiable safety rules

1. Mainnet trading is disabled by default.
2. Allowed safe modes are: `backtest`, `paper`, `shadow`, `bybit_demo`.
3. Mainnet requires all hard gates:
   - `ENVIRONMENT=mainnet`
   - `TRADING_MODE=live_mainnet`
   - `ENABLE_MAINNET_TRADING=true`
   - `MAINNET_ACKNOWLEDGEMENT="I understand this can lose real money"`
   - valid mainnet API keys;
   - safe risk config;
   - allowed symbol;
   - approved champion strategy version;
   - approved model/scoring version if ML is used;
   - emergency stop inactive;
   - all startup checks pass.
4. Never hardcode secrets.
5. Never commit or package `.env`, `.env.*`, local credentials, `.venv`, `.git`, caches, logs, backups, or raw data dumps.
6. API keys must come from environment variables or excluded secret files only.
7. API keys must not have withdrawal permission.
8. Start with approximately `$100` capital assumption for demo/live risk config.
9. Risk must be conservative.
10. Prefer no trade over violating risk.
11. If exchange minimum order size makes risk too large, reject the trade.
12. No martingale.
13. No revenge trading.
14. No uncontrolled averaging down.
15. No grid escalation.
16. No leverage escalation to recover losses.
17. No unrestricted online learning.
18. Live model/config must not self-modify during trading.
19. ML may score, filter, rank, or adjust regime confidence only inside documented limits.
20. ML must never place trades, generate unrestricted buy/sell signals, or bypass deterministic risk.
21. Do not weaken safety tests to make implementation easier.
22. Do not claim planned functionality is implemented.
23. Do not hide failing tests.
24. Strategy/alpha modules propose candidates. Scoring ranks candidates. Risk approves. Execution executes.
25. Never bypass deterministic risk authority.

---

## 3. Instance isolation

This repository may run side by side with:

- `crypto-trading-bot-codex`
- `crypto-trading-bot-claude`

This repository is `crypto-trading-bot-opus`.

Required Opus settings:

- `BOT_INSTANCE_ID=opus`
- `BOT_NAME=crypto-trading-bot-opus`
- `ORDER_CLIENT_ID_PREFIX=CBOT_OPUS`
- `API_PORT=8003`
- `DASHBOARD_PORT=8503`
- `PUBLIC_DASHBOARD_URL=https://crypto-bot-opus.datonum.com`

Rules:

1. All operational records must include `bot_instance_id`.
2. Paper/shadow/demo/live startup must fail without `BOT_INSTANCE_ID`.
3. Demo/live startup must fail without `ORDER_CLIENT_ID_PREFIX`.
4. The bot must only manage orders with matching client order ID prefix.
5. The bot must accept `CBOT_OPUS`-owned orders.
6. The bot must reject foreign prefixes such as `CBOT_CODEX` and `CBOT_CLAUDE`.
7. Clean comparison requires separate Bybit demo accounts or subaccounts.
8. Same-account same-symbol execution is unsafe for clean comparison.
9. Mainnet multi-agent comparison is not allowed by default.
10. Do not share API keys, database, dashboard port, logs, Docker volumes, or risk state with other implementations.

---

## 4. Architecture direction

Use Python 3.11 and `uv` unless a specific task explicitly changes this.

Prefer:

- FastAPI;
- PostgreSQL;
- SQLAlchemy 2.x;
- Alembic;
- Pydantic v2;
- pytest;
- ruff;
- mypy strict;
- Docker Compose;
- structured logging;
- pandas/polars for analytics;
- numpy;
- scikit-learn for first ML models.

Use Decimal for:

- money;
- price;
- quantity;
- fees;
- funding;
- PnL;
- risk values.

Avoid:

- Kubernetes;
- Kafka;
- complex microservices;
- GPU infrastructure;
- deep learning at this stage;
- hidden global state;
- magic constants;
- optimistic financial assumptions;
- broad exception swallowing;
- mixing strategy, risk, scoring, and execution logic.

---

## 5. Trading modes

Implement and preserve these modes:

- `backtest`
- `paper`
- `shadow`
- `bybit_demo`
- `live_mainnet`

Rules:

- `backtest` uses historical data only.
- `paper` simulates orders internally.
- `shadow` generates theoretical order intents but does not place orders.
- `bybit_demo` may place demo/test orders only.
- `live_mainnet` must be disabled by default and requires all hard gates.

---

## 6. Current trading scope

The system is now multi-symbol, not ETH-only.

### Exact universe requirement

- Trade universe size: exactly `50` symbols.
- Market context symbols: `BTCUSDT` and `ETHUSDT`.
- Exchange/market: Bybit USDT perpetual futures.
- Universe construction: select the top 50 Bybit USDT perpetual symbols by liquidity from available historical data.
- If `BTCUSDT` or `ETHUSDT` are not in the top 50, include them for market context but do not increase the trade universe above 50.
- A symbol is eligible only after:
  - at least 90 days of valid 1m candles;
  - 7-day average quote volume above the top-50 cutoff;
  - missing 1m bars <= 0.5% over the evaluated period;
  - exchange metadata is available or safely defaulted for backtest-only research.
- Range coverage (DOWNLOAD_VALIDATION / `data/historical_csv.py`) requires **internal completeness** (missing 1m bars within `[first, last]` <= 0.5%) plus data extending through the requested `end`. A first candle **later** than the requested `start` is acceptable — over a long window a symbol may list mid-window, or its 1m history may begin after its `launchTime` metadata (e.g. XMRUSDT started ~3 weeks after its stated launch); the timestamp-aligned backtest activates each symbol when its data begins (§8). It does **not** require coverage all the way back to `start`.

#### Established-crypto-only filtering (implemented)

The selection (`research/acquisition.py::select_symbols`) excludes pollutants that previously distorted research:

- Non-crypto perps are dropped by `base_coin` (`NON_CRYPTO_BASES`: tokenized commodities/metals `XAU`, `XAUT`, `XAG`, `XAGT`, `XPT`, `XPD`, `PAXG` and tokenized fiat `EUR`, `GBP`, `JPY`, `USD`). These are not crypto and were the worst Gate-A losers.
- Recently-listed symbols are dropped (`DEFAULT_MIN_LISTING_AGE_DAYS = 365`, via Bybit `launchTime`) so only established crypto is eligible, not freshly-listed memecoins. `now` is the run's end date, so the age filter is relative to the backtest window. `min_listing_age_days = 0` disables it.
- The selection artifact records `excluded_non_crypto`, `excluded_recent_listings`, `min_listing_age_days`, and `eligible_ranked` (the ranked replacement pool used by rotation).

#### Versioned universe policy (implemented)

The universe is **frozen and versioned** (`research/universe_policy.py`), not re-ranked daily. Three tiers:

- `test_24h_liquidity` — 24h volume; smoke/testing only; never demo/live eligible.
- `research_30d` / `stable_30d_fallback` — 30d liquidity; research only; not demo/live eligible.
- `stable_90d_liquidity` — 90d liquidity; the only source a demo/live universe may use (requires 50 symbols, BTC/ETH present, continuity >= 0.995).

#### Monthly universe rotation (implemented, disabled by default)

`research/universe_rotation.py` + `research/universe_state.py` implement a once-per-month rotation: drop the bottom 5 members (composite keep-score: liquidity `0.40`, executed-trade count `0.30`, realised net R `0.30`) and add 5 fresh symbols not in the universe within a re-entry cooldown (default `75` days). Invariants: size preserved exactly (remove == add), BTC/ETH never rotated out, deterministic. The canonical state (frozen symbols, `last_rotated_at`, membership history, per-symbol activity) persists in `universe_state.json` at the research-runs root. `step_symbol_selection` seeds/carries/rotates; `step_candidate_generation` feeds per-symbol activity back.

Rotation is **off by default** (`StepContext.universe_rotation_enabled = False`); the dashboard reads env `UNIVERSE_ROTATION_ENABLED` (default `false`). It is intended for demo/live later — research/backtest runs keep a stable frozen universe (rotating would force re-downloading long history). Enable explicitly with `UNIVERSE_ROTATION_ENABLED=true`.

### Exact timeframe requirement

- Base raw candles: `1m`.
- Resampled features: `5m`, `15m`, `1h`, `4h`.
- Decision cycle: every closed `5m` candle.
- Regime primary timeframe: `5m`.
- Regime context: `15m` and `1h`.
- Entry timing: candidate generated after a closed decision candle; simulated fill no earlier than the next candle open.

---

## 7. Data requirements

Start with:

- OHLCV klines: `1m`, resampled to `5m`, `15m`, `1h`, `4h`;
- ticker if available;
- mark price if available;
- best bid/ask if available;
- funding rate/history if available;
- open interest if available;
- own orders/fills/positions in demo/live.

Historical candles are sufficient for `Dataset V1`. Funding and open interest are optional overlays until coverage is sufficient.

### Dataset versions

#### Dataset V1 — candles only

Must include:

- OHLCV-derived features;
- multi-timeframe features;
- relative strength features;
- volatility features;
- liquidity proxy from quote volume;
- regime scores;
- candidate signal records;
- simulated candidate labels.

#### Dataset V2 — candles + funding

Add:

- `has_funding`;
- `funding_rate`;
- `funding_zscore_30d`;
- `funding_percentile_30d`;
- `funding_sign`;
- `time_to_next_funding_minutes`.

#### Dataset V3 — candles + funding + open interest

Add:

- `has_open_interest`;
- `oi_change_15m`;
- `oi_change_1h`;
- `oi_zscore_30d`;
- `price_up_oi_up`;
- `price_up_oi_down`;
- `price_down_oi_up`;
- `price_down_oi_down`.

Funding/OI missing values must be neutral, with explicit missing flags. Do not drop candidate rows only because funding/OI is missing.

---

## 8. Backtesting correctness

The backtest engine must be no-lookahead and execution-aware.

Rules:

1. A signal computed from closed bar `i` may fill no earlier than bar `i+1` open.
2. A multi-symbol replay must be timestamp-aligned, not index-aligned.
3. Symbols with different launch dates must not be forced into the same array index.
4. Missing candles must be detected and logged.
5. If stop and target are both touched inside one candle and intrabar order is unknown, use conservative stop-first resolution or mark ambiguous.
6. Never assume target was hit before stop unless intrabar data proves it.
7. Fees, spread, slippage, and funding estimate must be included.
8. Every candidate must store feature snapshots from decision time only.
9. Every report must show cost-adjusted net PnL and expectancy in R.
10. Previous multi-symbol reports are not promotion evidence until same-bar entry and timestamp alignment are fixed.

---

## 9. Portfolio risk rules

The centralized portfolio risk manager is mandatory.

Exact defaults:

- `risk_per_trade_pct = 0.5%`
- `max_total_risk_pct = 1.5%`
- `max_total_at_risk_positions = 1` until a strategy passes paper; then `2` maximum.
- `max_total_open_positions = 5`
- `max_correlated_same_direction_risk_pct = 1.0%`
- `max_new_positions_per_decision_cycle = 1`
- `max_new_positions_per_15m = 2`

Correlation groups must be explicit. Do not let all symbols silently default to one group in production research.

Required groups:

- `btc_major`
- `eth_major`
- `sol_high_beta_l1`
- `large_cap_l1`
- `defi`
- `ai_data`
- `meme`
- `exchange_tokens`
- `low_liquidity_high_beta`

If a symbol has no assigned group, it must be assigned to `low_liquidity_high_beta` and receive a liquidity penalty.

> **Implementation status — partial.** The portfolio risk manager (`portfolio/risk_manager.py`) enforces per-group same-direction exposure caps (`max_correlated_same_direction_risk_pct`) via each `SymbolConfig.correlation_group`, and the risk defaults above all match the code. **However the 9 named groups above are NOT yet populated** — the symbol registry currently defaults every symbol to a single `crypto_major` group (`portfolio/symbol_config.py`). This is exactly the "all symbols silently default to one group" condition this section warns against, and must be fixed before any multi-symbol production-research promotion (assign each universe symbol to its real group, defaulting unknowns to `low_liquidity_high_beta`).

---

## 10. RegimeRouterV2

Replace hard-label regime routing with a deterministic probabilistic router plus bounded ML confidence overlay.

### Production regimes

Exactly these 5 production regimes are allowed:

1. `trend_up`
2. `trend_down`
3. `range`
4. `breakout_expansion`
5. `no_trade_chop`

`transition` is a state, not a strategy regime.

### Required output

Every regime decision must include:

- `timestamp`
- `symbol`
- `primary_timeframe`
- `context_timeframes`
- `candidate_regime`
- `active_regime`
- `is_transitioning`
- `min_dwell_remaining_bars`
- `confidence`
- `trend_up_score`
- `trend_down_score`
- `range_score`
- `breakout_score`
- `chop_score`
- `ml_confidence_adjustment`
- `no_trade_reason`
- `reason_codes`
- `feature_snapshot`

### Exact hysteresis rules

- Candidate regime uses the highest score.
- New tradeable regime may become active only if candidate score >= `0.67` for 3 of the last 5 closed 5m bars.
- Current tradeable regime remains active while its score >= `0.45`.
- Current regime exits if its score < `0.45` for 3 of the last 5 closed 5m bars.
- Tradeable regime minimum dwell: 6 closed 5m bars.
- No-trade regime minimum dwell: 3 closed 5m bars.
- Any hard no-trade override activates immediately.
- During transition, no new entries are allowed.

### Hard no-trade overrides

These override scoring immediately:

- stale data;
- missing required candles;
- abnormal one-bar move > 5.0% on 5m;
- spread above risk limit;
- liquidity below eligibility threshold;
- more than 4 regime flips in the last 2 hours;
- BTCUSDT or ETHUSDT market context in `no_trade_chop` with confidence >= 0.70.

### Regime ML overlay

`RegimeMLConfidenceModel` is auxiliary only.

Rules:

- It receives past/current features only.
- It may adjust deterministic confidence by at most `±0.10`.
- It cannot change active regime directly.
- It cannot convert no-trade to tradeable.
- It cannot bypass transition, min dwell, stale-data, liquidity, spread, risk, or emergency gates.
- It must be disabled by default until walk-forward evaluation passes.

### Regime ML labels

Train on historical windows with labels derived from future outcomes for research only. Production inference must use past/current features only.

Required labels:

- `label_best_family_next_12_5m_bars`: one of `trend`, `range`, `breakout`, `no_trade` based on which alpha family would have produced best cost-adjusted R over the next 12 closed 5m bars.
- `label_forward_volatility_state_next_12_5m_bars`: one of `compression`, `normal`, `expansion`, `high`.
- `label_directional_efficiency_next_12_5m_bars`: continuous value in [0, 1].

Use the ML model only to improve confidence calibration, not to create trades.

---

## 11. Candidate signal and scoring architecture

Do not use first-valid-signal as the production selection rule.

Correct flow:

```text
universe snapshot
→ per-symbol regime router
→ alpha modules emit candidates
→ hard candidate gates
→ deterministic rules score
→ optional ML signal quality score
→ penalties
→ ranked selection
→ portfolio risk approval
→ execution
```

### CandidateSignal required fields

Each candidate must include:

- `candidate_id`
- `timestamp`
- `symbol`
- `strategy_module`
- `direction`
- `entry_reference_price`
- `stop_loss`
- `take_profit`
- `planned_rr`
- `risk_distance_pct`
- `active_regime`
- `regime_confidence`
- `regime_scores`
- `market_context`
- `feature_snapshot`
- `rules_score_components`
- `rules_score`
- `ml_expected_R`
- `ml_probability_positive_R`
- `ml_probability_stop_first`
- `ml_score`
- `correlation_penalty`
- `slippage_penalty`
- `crowding_penalty`
- `transition_penalty`
- `final_score`
- `hard_rejection_reason`
- `selection_status`

### RulesScoreV1 exact weights

Base weighted score:

- regime confidence: `0.22`
- setup quality: `0.18`
- relative strength/weakness: `0.18`
- liquidity quality: `0.12`
- volatility quality: `0.10`
- RR quality: `0.10`
- market alignment: `0.10`

Penalties:

- correlation penalty: max `-0.20`
- slippage penalty: max `-0.20`
- crowding/funding penalty: max `-0.15`
- transition penalty: `-0.15`

Thresholds:

- `rules_score >= 0.62` required before ML approval can matter.
- `final_score >= 0.66` required before portfolio risk evaluation.

Tie-break order:

1. `final_score DESC`
2. `liquidity_rank ASC`
3. `regime_confidence DESC`
4. `symbol ASC`
5. `candidate_id ASC`

---

## 12. ML signal quality model

ML must train only on candidate snapshots, not on all candles as raw prediction rows.

Correct question:

> Is this already-generated candidate worth portfolio risk compared with other candidates available now?

### ML V1 model requirements

Use scikit-learn models first:

- `HistGradientBoostingRegressor` for `ml_expected_R`;
- `HistGradientBoostingClassifier` for `ml_probability_positive_R`;
- `HistGradientBoostingClassifier` for `ml_probability_stop_first`.

Exact model defaults:

- `max_iter=300`
- `learning_rate=0.05`
- `max_leaf_nodes=31`
- `l2_regularization=0.1`
- `random_state=42`

Do not use neural networks, LSTM, transformers, reinforcement learning, or online learning.

### Labels

Required labels per candidate:

- `realized_R_after_fees_slippage_funding`
- `MFE_R`
- `MAE_R`
- `label_positive_R`
- `label_stop_first`
- `label_hit_1R_before_stop`
- `label_hit_2R_before_stop`
- `time_to_MFE_bars`
- `time_to_exit_bars`

### Feature groups

Required feature groups:

1. Signal identity:
   - strategy module;
   - direction;
   - expected holding class;
   - symbol liquidity tier, not raw symbol as primary feature.
2. Regime:
   - active regime;
   - candidate regime;
   - all regime scores;
   - confidence;
   - dwell time;
   - flips last 2 hours;
   - transition flag.
3. Multi-timeframe context:
   - returns 5m, 15m, 1h, 4h, 24h;
   - slope 15m/1h;
   - distance to VWAP/EMA band;
   - distance from recent high/low.
4. Cross-sectional:
   - return rank 15m, 1h, 4h, 24h;
   - volatility-adjusted return rank;
   - return vs BTCUSDT;
   - return vs ETHUSDT;
   - return vs universe median;
   - volume rank.
5. Volatility:
   - ATR percentile;
   - realized volatility percentile;
   - BB/Keltner width percentile;
   - compression score;
   - expansion score.
6. Setup quality:
   - module-specific features for pullback, breakout, failed breakout, squeeze, and shock modules.
7. Liquidity/slippage:
   - quote volume 5m/1h/24h;
   - volume z-score;
   - spread if available;
   - slippage estimate;
   - candle wickiness.
8. Funding/OI overlay:
   - only when available, with missing flags.
9. Portfolio context:
   - remaining risk budget;
   - same-direction exposure;
   - same-group exposure;
   - correlation with open positions;
   - recent portfolio drawdown;
   - loss streak today.

### ML scoring formula

Compute:

```text
ml_score =
    0.45 * normalized_expected_R
  + 0.40 * probability_positive_R
  - 0.15 * probability_stop_first
```

Normalize expected R by clipping to `[-1.0, +2.0]` and mapping to `[0, 1]`.

Hybrid score:

```text
final_score =
    0.60 * rules_score
  + 0.40 * ml_score
  - correlation_penalty
  - slippage_penalty
  - crowding_penalty
  - transition_penalty
```

ML cannot approve a candidate if `rules_score < 0.62`.

---

## 13. Alpha modules

Do not keep adding retail indicator strategies. Implement alpha modules as candidate generators.

Exactly five modules are allowed in the current roadmap.

### Module 1 — RelativeStrengthPullbackModule

Status: production research.

Allowed regimes:

- long only in `trend_up`;
- short only in `trend_down`.

Required conditions:

- symbol in top 20% relative strength rank for long;
- symbol in bottom 20% relative strength rank for short;
- pullback depth between `0.5 ATR` and `1.6 ATR`;
- no structure break on 15m;
- 5m reclaim/continuation trigger;
- planned RR >= `1.8`;
- expected move >= `3.0x` round-trip cost.

### Module 2 — CompressionBreakoutRankedModule

Status: production research.

Allowed regime:

- `breakout_expansion` only.

Required conditions:

- compression percentile <= `25` before breakout;
- close outside 20-bar Donchian range;
- candle body >= `55%` of range;
- close location >= `70%` in breakout direction;
- volume z-score >= `1.0` or quote-volume rank top 30%;
- planned RR >= `2.0`;
- expected move >= `3.5x` round-trip cost.

### Module 3 — FailedBreakoutTrapModule

Status: production research.

Allowed regime:

- `range` only.

Required conditions:

- range age >= `24` closed 5m bars;
- price breaks outside range boundary;
- no follow-through within 2 closed 5m bars;
- close returns inside range;
- rejection wick >= `35%` of candle range;
- target = range midpoint or VWAP, whichever is closer;
- planned RR >= `1.2`.

### Module 4 — FundingOISqueezeContinuationModule

Status: experimental only.

Allowed regimes:

- `breakout_expansion`;
- `trend_up`;
- `trend_down`.

Requirements:

- funding and OI features must be present;
- at least 20,000 historical candidate rows with funding/OI coverage before ML use;
- no promotion before separate funding/OI walk-forward gate.

### Module 5 — MarketShockRelativeStrengthModule

Status: experimental only.

Allowed after market shock:

- BTCUSDT or ETHUSDT moves at least `1.5%` over 30 minutes;
- universe breadth stabilizes for at least 3 closed 5m bars.

Long candidates:

- symbol falls less than universe median;
- reclaims VWAP before universe median;
- holds higher low.

Short candidates:

- symbol bounces less than universe median;
- fails VWAP reclaim;
- remains bottom 20% relative strength.

---

## 14. Strategy validation gates

Never skip gates.

### Gate A — Backtest to paper

Required:

- no known leakage;
- timestamp-aligned multi-symbol replay;
- conservative fees/slippage/funding;
- candidate log available;
- top-score bucket outperforms bottom-score bucket out-of-sample;
- ranked selector beats first-valid baseline out-of-sample;
- router value added is positive;
- cost-adjusted expectancy reported;
- no critical test failures.

Minimum numerical thresholds:

- candidate rows >= `3000` total;
- executed trades in OOS >= `300`;
- OOS profit factor >= `1.15`;
- OOS average R >= `0.05R`;
- top 20% score bucket average R > middle 60% average R;
- middle 60% average R > bottom 20% average R;
- max drawdown <= `12%` in research capital simulation;
- no single symbol contributes more than `35%` of OOS net profit.

### Gate B — Paper to shadow

Required:

- paper trades >= `100`;
- no duplicate decisions;
- stale data handled;
- no-trade decisions logged;
- dashboard/API usable;
- scoring distributions remain ordered by buckets.

### Gate C — Shadow to Bybit demo

Required:

- shadow trades/signals >= `100`;
- order intents valid;
- risk engine stable;
- emergency stop works;
- config safe;
- all safety tests pass;
- instance isolation checks pass.

### Gate D — Demo to mainnet

Required:

- demo trades >= `100`;
- real fees/slippage captured;
- reconciliation stable;
- no unresolved API issues;
- acceptable execution quality;
- OOS/paper/demo degradation explained;
- manual review;
- explicit config gates;
- withdrawal-disabled key;
- hard loss limits.

### Gate E — Scaling

Required:

- positive expectancy over at least `300` live/demo trades;
- acceptable max drawdown;
- profit factor >= `1.20`;
- no recent risk incidents;
- no unresolved reconciliation issues;
- manual or explicit config approval.

---

## 15. Metrics and analytics

Implement and document formulas for:

- net profit;
- gross profit;
- gross loss;
- total fees;
- slippage estimate;
- funding;
- trade count;
- win rate;
- average R;
- expectancy;
- expectancy in R;
- profit factor;
- planned RR;
- realized RR;
- max drawdown;
- equity curve;
- drawdown curve;
- performance by symbol, side, module, regime, score bucket, market context, session/time-of-day;
- router value added;
- first-valid baseline comparison;
- random-valid baseline comparison;
- score bucket monotonicity;
- regime confusion cost.

Definitions:

- Profit Factor = `gross_profit / abs(gross_loss)`.
- Expectancy = `(win_rate * average_win) - (loss_rate * abs(average_loss))`.
- Expectancy in R = average R multiple per trade.
- R multiple = `net_pnl / initial_risk_at_stop`.
- Net Profit = realized PnL after fees, slippage estimate, spread estimate, and funding estimate.
- Router Value Added = performance with regime/scoring router minus performance without router.

### Implemented metric surfaces

- **Currency-based** (`analytics/metrics.py::PerformanceMetrics` over `BacktestTrade`): net/gross profit, fees/slippage/spread/funding, win rate, average win/loss, expectancy, average R, expectancy in R, profit factor, planned/realized RR, max drawdown, equity + drawdown curves, streaks. Grouped via `analytics/breakdowns.py` (by side / strategy / strategy_version / session / regime).
- **R-multiple** (`analytics/r_metrics.py`): win rate, average win R, average loss R, expectancy in R, profit factor (in R), MFE/MAE in R (incl. winner MAE / loser MFE), largest win/loss R, total R. Grouped by **symbol, strategy, side, and time (day, week, month)**. `CANDIDATE_GENERATION` writes `trade_metrics_report.json` with this report over two populations: `executed` (the runner's real trade book) and `passing` (all hard-gate-cleared candidates, independent re-sim). Per-module/per-regime entry-quality (capped vs no-target) is in `entry_quality_report.json` (`analytics/entry_quality.py`).

---

## 16. Required project structure

Use this package name:

```text
src/crypto_trading_bot/
```

Do not use:

- `crypto_trading_bot_opus`
- `crypto_trading_bot_claude`
- `crypto_trading_bot_codex`

Expected top-level folders:

- `src/crypto_trading_bot/`
- `tests/`
- `docs/`
- `scripts/`

Additional expected modules for the next roadmap:

- `src/crypto_trading_bot/regime/router_v2.py`
- `src/crypto_trading_bot/regime/ml_confidence.py`
- `src/crypto_trading_bot/signals/candidates.py`
- `src/crypto_trading_bot/scoring/rules_score.py`
- `src/crypto_trading_bot/scoring/hybrid_score.py`
- `src/crypto_trading_bot/alpha/relative_strength_pullback.py`
- `src/crypto_trading_bot/alpha/compression_breakout_ranked.py`
- `src/crypto_trading_bot/alpha/failed_breakout_trap.py`
- `src/crypto_trading_bot/alpha/funding_oi_squeeze.py`
- `src/crypto_trading_bot/alpha/market_shock_relative_strength.py`
- `src/crypto_trading_bot/ml/signal_quality.py`
- `src/crypto_trading_bot/ml/candidate_dataset.py`
- `src/crypto_trading_bot/backtest/timestamp_replay.py`

---

## 17. Immediate corrective roadmap

Do not restart from Phase 0. The existing implementation is substantial. Apply this corrective roadmap.

> **Status: phases R1–R9 are all implemented** (see §20 for the authoritative module map). What remains is **validation, not construction**: the directional book has not yet passed Gate A after costs at full scale. The last full-scale Gate A failed, but that run was confounded (broken regime detector, a too-short window, a polluted universe); all three confounds are now fixed (regime scoring rewritten, established-crypto-only universe, wider-history download). The corrective roadmap must be re-validated on the clean setup before any promotion claim — see §19.

### Phase R1 — Secret and packaging safety

Goal: prevent credential leakage in future archives.

Acceptance:

- export script excludes local secrets and heavy/generated folders;
- secret scanner blocks unsafe packages;
- docs require key/password rotation if secrets were shared.

### Phase R2 — Multi-symbol backtest correctness

Goal: make multi-symbol replay trustworthy.

Acceptance:

- no same-bar fills;
- timestamp-aligned event replay;
- dynamic symbol activation;
- gap handling;
- tests for all timing/alignment cases.

### Phase R3 — Candidate event model

Goal: make all candidate signals inspectable and trainable.

Acceptance:

- all candidates persisted/logged;
- all candidates labeled independently;
- selected and non-selected candidates available for ML/scoring analysis.

### Phase R4 — RulesScoreV1 and ranked selector

Goal: replace first-valid selection.

Acceptance:

- deterministic scoring;
- ranked candidate selection;
- baseline comparisons vs first-valid and random-valid.

### Phase R5 — RegimeRouterV2

Goal: stable, score-based, multi-timeframe regime routing.

Acceptance:

- scores/confidence/hysteresis/min-dwell/transition/no-trade overrides implemented;
- no regime flips every candle;
- no excessive lag after breakout;
- regime confusion cost reported.

### Phase R6 — MLSignalQualityV1

Goal: ML as candidate quality scorer.

Acceptance:

- trains on candidate snapshots;
- predicts expected R / positive R / stop-first;
- passes walk-forward and score bucket gates;
- cannot bypass rules/risk gates.

### Phase R7 — RegimeMLConfidenceV1

Goal: bounded ML confidence overlay for regime router.

Acceptance:

- confidence adjustment bounded to ±0.10;
- no direct regime switching;
- no no-trade override bypass.

### Phase R8 — Alpha module implementation

Goal: implement exactly five alpha modules, with only the first three entering production research.

Acceptance:

- each module has contract, features, tests, reason codes, and candidate outputs;
- modules 4–5 stay experimental.

### Phase R9 — Updated promotion gates

Goal: make promotion depend on scoring/router evidence, not raw backtest PnL.

Acceptance:

- top-score bucket monotonicity required;
- router value added required;
- first-valid baseline beaten;
- random-valid baseline beaten;
- no single-symbol dependency.

---

## 18. Working protocol

For every task:

1. Read `CLAUDE.md`.
2. Inspect current repository state.
3. Identify the exact phase.
4. Do not jump ahead without instruction.
5. Make a short implementation plan.
6. Implement a small coherent slice.
7. Add or update tests.
8. Run quality checks.
9. Update docs if behavior changed.
10. Summarize:
    - files changed;
    - design decisions;
    - tests run;
    - failures if any;
    - known limitations;
    - whether acceptance criteria are met;
    - recommended next task.

Quality commands:

```bash
uv sync --extra dev
uv run ruff check .
uv run mypy src
uv run pytest -m 'not slow'
```

Run full pytest when practical:

```bash
uv run pytest
```

Never claim full tests passed unless they completed.

---

## 19. Forbidden claims

Do not say:

- “strategy is profitable” unless validation reports prove it after costs;
- “ML improves performance” unless top-score buckets outperform out-of-sample;
- “regime detector works” unless router value added and regime confusion cost support it;
- “demo-ready” unless Gates A–C pass;
- “mainnet-ready” unless Gates A–D pass and explicit human review approves.

---

## 20. Implementation status (source of truth)

This section maps the spec above to what is actually built, as of this revision. It is the authoritative reconciliation: where a section above describes an intended behaviour, the status below states whether it exists, is partial, is experimental, or is disabled. Update this section whenever behaviour changes.

### Implemented and spec-aligned

- **Package layout (§16):** `src/crypto_trading_bot/` with `alpha/`, `regime/`, `scoring/`, `signals/`, `ml/`, `backtest/`, `research/`, `execution/`, `portfolio/`, `risk/`, `safety/`, `analytics/`, `features/`, `data/`, `domain/`, `exchange/`, `dashboard/`, `db/`, `config/`. All §16 "expected modules" exist.
- **Trading modes (§5):** all five `TradingMode` values exist (`domain/enums.py`). `backtest`, `paper`, `shadow`, `bybit_demo` are wired; `live_mainnet` is disabled by default behind the hard gates. There is **no mainnet execution runner** yet (demo runner only) — mainnet is config-gated, not built.
- **Alpha modules (§13):** exactly five (`alpha/__init__.py`). Production (`PRODUCTION_MODULES`): `RelativeStrengthPullback`, `CompressionBreakoutRanked`, `FailedBreakoutTrap` — all structure/pivot-based entries. Experimental (kept out of `PRODUCTION_MODULES`): `FundingOISqueezeContinuation`, `MarketShockRelativeStrength`. Note: per a measured decision, the compression module is allowed to fire in `range` as well as `breakout_expansion`.
- **RegimeRouterV2 (§10):** `regime/router_v2.py`. Five production regimes; trend magnitude uses **net directional travel in ATR units** (`net_move_atr`), not EMA displacement (the prior bug that caused a range monoculture); hysteresis `0.67` enter / `0.45` exit, 3-of-5 confirmation, 6-bar dwell, transition buffer, and the hard no-trade overrides (stale/gap, too-many-flips, extreme wickiness at ratio `4.0`, chaotic volatility, timeframe conflict). `htf_directional_bias` (own 15m+1h, blended `0.3*15m + 0.7*1h`) is the single market-direction source the directional modules gate on.
- **Regime ML overlay (§10):** `regime/ml_confidence.py`. Bounded to `±0.10`, only on settled tradeable regimes, cannot switch regime or bypass no-trade/gates, **disabled by default** (no model = 0.0 adjustment).
- **Scoring (§11, §12):** `scoring/rules_score.py` (7 weighted components summing to 1.0 + the four penalty caps), `scoring/hybrid_score.py` (rules gate at `0.62`, blend `0.60*rules + 0.40*ml`, ML cannot rescue a sub-gate setup). Ranked selector with the §11 tie-break.
- **ML signal quality (§12):** `ml/signal_quality.py` — the three `HistGradientBoosting` models with the exact §12 hyperparameters, the `0.45/0.40/-0.15` ml_score formula, trained offline on candidate snapshots only. `ml/candidate_dataset.py` does unbiased per-candidate next-bar-fill labelling with the R-explosion guard (`_MIN_RISK_FRACTION`).
- **Backtest correctness (§8):** `backtest/timestamp_replay.py` — event-time (timestamp-aligned) replay, per-symbol warmup, next-bar fill, gap detection, conservative stop-first on both-touched.
- **Memory-bounded replay:** `DATA_VALIDATION` / `UNIVERSE_SELECTION` stream per symbol (one symbol's candles at a time); `CANDIDATE_GENERATION` streams the cross-sectional replay in contiguous TIME CHUNKS (per-symbol rolling buffers + warmup/forward overlap, `StepContext.candidate_chunk_days`, default 180) so a multi-year × 50-symbol run never holds all ~100M candles at once. Small/undated runs take the single full-load path (unchanged). Chunk boundaries reset regime state and re-warm over the overlap — a small, documented approximation vs a single continuous run.
- **Gate A (§14):** `research/gate_a.py` (the canonical one the `backtest_gate` step uses) enforces the full §14 thresholds — `>= 3000` candidates, `>= 300` executed OOS, PF `>= 1.15`, avg R `>= 0.05`, DD `<= 12%`, no symbol `> 35%`, score-bucket monotonicity, and the first-valid/random-valid baseline + router-value-added comparisons. (`backtest/gate_a.py` is a separate, looser helper — do not confuse the two.)
- **Research workflow (§14 chain):** `research/workflow.py` — steps through `ml_training` and `backtest_gate` are implemented; `paper_gate`, `demo_gate`, `mainnet_gate` are visible-but-locked. Gates B and C produce evidence but never auto-promote (manual only). Gates D, E are not built.
- **Universe (§6):** established-crypto-only exclusions, versioned 90d policy, and monthly rotation — all as described in §6 above. Rotation is **off by default**.
- **Portfolio risk (§9):** `portfolio/risk_manager.py` — all the §9 numeric defaults match; per-group same-direction caps enforced; breakeven/risk-free positions count as zero open risk.

### Partial / known gaps

- **Correlation groups (§9):** the enforcement mechanism exists but the **9 named groups are not populated** — every symbol defaults to a single `crypto_major` group. Must be assigned before multi-symbol production research (see the note in §9).
- **Funding/OI datasets (§7 V2/V3):** the candle-only `Dataset V1` path is the one exercised; funding/OI overlays and modules 4–5 remain experimental and unproven.
- **No mainnet runner:** demo execution adapter exists; live execution path does not.

### Validation status (do not overstate — see §19)

- The directional candle-only book has **not** passed Gate A after costs at full (50-symbol) scale. The most recent full-scale run failed and was confounded; the three confounds (regime detector, window length, universe pollution) are now fixed and a re-validation on the clean setup is pending. Until that passes, no "profitable", "demo-ready", or "mainnet-ready" claim is permitted.
- Score buckets are monotone (a real R4/R9 win) and the regime detector's volatility axis is sound; its directional predictiveness and router value-added must be re-measured on the clean setup.
