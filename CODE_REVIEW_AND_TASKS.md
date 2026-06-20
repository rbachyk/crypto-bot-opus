# Crypto Trading Bot Opus — Code Review and Task List

Review date: 2026-06-20
Repository reviewed: uploaded `crypto-trading-bot-opus.zip`

## Executive verdict

The repository is a strong infrastructure implementation: settings safety, instance isolation, database schema, conservative single-symbol backtest, paper/shadow/demo paths, dashboard, strategy registry, validation gates, portfolio risk manager, and offline ML scaffolding already exist. The weak point is not plumbing; it is the research/selection layer:

- regime detection is still too hard-label / single-timeframe / weakly probabilistic;
- multi-symbol execution/backtest is not yet a true ranked candidate allocator;
- ML currently trains on executed trades, not all candidate signals, and predicts a binary target rather than expected R / stop-first risk;
- the multi-symbol runner has a timing problem that can create optimistic simulations;
- the uploaded archive contains real-looking secrets.

Do not promote any strategy to demo/live before fixing the backtest/scoring issues below.

---

## Critical issues

### C0-1 — Rotate secrets and clean repo/archive hygiene

**Evidence:** The uploaded archive contains `.env`, `.env.opus`, `.env.bak` with real-looking demo API credentials, bcrypt hash, and database passwords. Even if these files are git-ignored, they were present in the shared archive.

**Risk:** API/account compromise, database compromise, accidental reuse of leaked passwords.

**Tasks:**

1. Revoke/rotate the Bybit demo API key/secret that appeared in the archive.
2. Rotate the PostgreSQL password used in the `.env` files.
3. Replace dashboard auth hash/password.
4. Delete local `.env`, `.env.opus`, `.env.bak` from any exportable archive.
5. Add an export script that creates release/review zips with excludes: `.env*`, `.venv`, `.git`, `__pycache__`, `.mypy_cache`, `.ruff_cache`, `.pytest_cache`, `data/`, logs/backups.
6. Add a preflight secret scanner before packaging, failing on patterns: `BYBIT_*_SECRET=`, non-empty `BYBIT_*_KEY=`, `DATABASE_URL=.*:.*@`, `POSTGRES_PASSWORD=`, `DASHBOARD_AUTH_PASSWORD_HASH=`.

**Acceptance:** A new archive contains only `.env.example` and `.env.opus.example`, both with empty placeholders.

---

### C0-2 — Multi-symbol backtest has same-bar entry timing risk

**Evidence:** `PortfolioPaperRunner.run()` evaluates a strategy on `candles_by_symbol[symbol][: i + 1]`, then creates a proposal using `entry_price=candle.close`, and opens a simulated position at `when=candle.open_time` in the same loop iteration. This differs from the single-symbol `BacktestEngine`, which evaluates on bar `i` and enters at bar `i+1` open.

**Risk:** Lookahead / optimistic fill timing in the canonical multi-symbol evaluation path.

**Tasks:**

1. Refactor `PortfolioPaperRunner` to use explicit pending orders per symbol.
2. At bar `i`, first execute pending entries at bar `i` open.
3. Then manage exits on bar `i`.
4. Then evaluate new signals from closed bar `i` and store them as pending for bar `i+1`.
5. Add tests proving a signal generated on bar `i` cannot be filled on the same bar.
6. Re-run all multi-symbol strategy reports after this fix; previous results are not promotion evidence.

**Acceptance:** Multi-symbol runner matches single-symbol no-lookahead contract.

---

### C0-3 — Multi-symbol loop aligns symbols by index, not timestamp

**Evidence:** `run()` uses `n = min(len(candles_by_symbol[s]) for s in symbols)` and accesses `candles_by_symbol[symbol][i]` for every symbol.

**Risk:** Symbols with different launch dates, missing bars, gaps, or non-identical histories are silently misaligned. A candle at index 1000 for one symbol may represent a different timestamp than index 1000 for another.

**Tasks:**

1. Implement timestamp-aligned multi-symbol replay.
2. Build a common decision timeline from 1m timestamps.
3. For each timestamp, only process symbols that have a valid candle at that timestamp and pass freshness/gap checks.
4. Do not truncate all symbols to the shortest series.
5. Add dynamic universe activation: a symbol becomes eligible only after its first valid timestamp + warmup + liquidity threshold.
6. Add tests with two symbols starting at different timestamps and with one missing bar.

**Acceptance:** Multi-symbol replay is event-time aligned, not array-index aligned.

---

## High-priority architecture gaps

### C1-1 — Replace first-valid / symbol-order selection with ranked candidate allocation

**Current risk:** The system can spend risk budget on the first/noisiest symbol instead of the best risk-adjusted signal.

**Tasks:**

1. Add `CandidateSignal` domain object with: symbol, strategy_module, direction, entry_ref, stop, target, regime snapshot, feature snapshot, rules_score, optional ml scores, penalties, final_score.
2. Change each strategy module to emit candidates, not immediate selected trades.
3. Add `CandidateCollector` per decision cycle.
4. Decision cycle must collect candidates from all active symbols for the latest closed 5m bar.
5. Reject candidates that fail hard gates: no stop, invalid RR, non-tradeable regime, stale data, disabled symbol, excessive spread, missing warmup.
6. Score remaining candidates.
7. Sort by `final_score DESC`, then liquidity rank ASC, then symbol ASC for deterministic tie-break.
8. Submit only the top candidate to portfolio risk by default.

**Exact production rule:** `max_new_positions_per_decision_cycle = 1`, `max_new_positions_per_15m = 2`.

---

### C1-2 — Build a real scoring layer before ML control

**Tasks:**

1. Implement deterministic `RulesScoreV1` first.
2. Score components must be logged separately.
3. Use exact weights:
   - regime confidence: 0.22
   - setup quality: 0.18
   - relative strength/weakness: 0.18
   - liquidity quality: 0.12
   - volatility quality: 0.10
   - RR quality: 0.10
   - market alignment: 0.10
4. Penalties:
   - correlation penalty: up to -0.20
   - slippage penalty: up to -0.20
   - crowding/funding penalty: up to -0.15
   - regime transition penalty: -0.15
5. Hard threshold: `rules_score >= 0.62` before ML is allowed to approve.
6. ML can reduce or block a candidate; ML cannot approve a candidate below rules threshold.

---

### C1-3 — Current ML dataset is too narrow

**Evidence:** `ml/dataset.py` builds rows from `result.trades`, meaning only actually executed trades become training rows. It does not capture all candidates, rejected candidates, ranked candidates, missed candidates, or portfolio-gated candidates.

**Risk:** The model learns from a biased subset. It cannot learn which candidate among multiple simultaneous signals was best.

**Tasks:**

1. Create `candidate_events` dataset/table.
2. One row must equal one generated candidate signal, regardless of whether it was executed.
3. Store candidate outcome labels by simulating the candidate independently.
4. Store selection outcome: executed, rejected_by_rules, rejected_by_ml, rejected_by_portfolio, skipped_due_to_higher_ranked_candidate.
5. Build training datasets from `candidate_events`, not only closed trades.
6. Add quantile reports: top 20%, middle 60%, bottom 20% by score.

**Acceptance:** ML/scoring can prove that higher-scored candidates have higher out-of-sample expectancy than lower-scored candidates.

---

### C1-4 — ML target should be expected R, not only win probability

**Current state:** `LogisticRegressionModel` predicts probability of `take_profit` before stop.

**Problem:** A +0.2R trade and +3.0R trade are not equivalent. Win/loss is not the economic objective.

**Tasks:**

1. Add regression label: `realized_R_after_fees_slippage_funding`.
2. Add classification labels:
   - `label_positive_R`
   - `label_stop_first`
   - `label_top_bucket_candidate`
3. Train model outputs:
   - `ml_expected_R`
   - `ml_probability_positive_R`
   - `ml_probability_stop_first`
4. Final ML contribution:
   - normalize expected_R to [0, 1] using clipped range [-1.0R, +2.0R]
   - probability_positive_R weight: 0.40
   - expected_R score weight: 0.45
   - stop_first penalty weight: 0.15

---

### C1-5 — Regime detector needs probabilistic scoring + hysteresis + ML auxiliary layer

**Current state:** Base detector returns one hard regime label and `confidence=None`. Stable detector adds confirmation hysteresis but is not the canonical backtest/live router. Alternative ADX/choppiness detectors exist as separate approaches.

**Tasks:**

1. Implement `RegimeRouterV2` that returns scores for exactly these 5 production regimes:
   - `trend_up`
   - `trend_down`
   - `range`
   - `breakout_expansion`
   - `no_trade_chop`
2. Add `transition` as state, not a strategy regime.
3. Add score outputs: `trend_up_score`, `trend_down_score`, `range_score`, `breakout_score`, `chop_score`.
4. Add confidence: `confidence = top_score - second_score` clipped to [0, 1].
5. Add hysteresis:
   - enter new tradeable regime only if top score >= 0.67 for 3 of last 5 closed 5m bars;
   - exit current regime if its score < 0.45 for 3 of last 5 closed 5m bars;
   - any no-trade override activates immediately.
6. Add minimum dwell:
   - tradeable regimes: 6 closed 5m bars minimum;
   - no-trade regimes: 3 closed 5m bars minimum.
7. Add transition behavior:
   - no new entries during transition;
   - existing positions may be managed.
8. Add `RegimeMLConfidenceModel` as auxiliary only:
   - it can adjust confidence by ±0.10 max;
   - it cannot convert a no-trade regime into a tradeable regime;
   - it cannot bypass hysteresis/min-dwell.

---

## Medium-priority improvements

### C2-1 — Add fixed deterministic research universe size

**Exact requirement:** trade universe size is exactly `50` symbols.

The agent must not choose 20, 30, or 100. The system must select the top 50 Bybit USDT perpetual symbols by rolling 30-day quote volume from available historical data. BTCUSDT and ETHUSDT must always be included in market context; if either is outside the top 50, include it for context but not as an extra trade slot.

Eligibility rules:

- minimum 90 days of valid 1m candles after warmup;
- 7-day average quote volume must be above the 50-symbol cutoff;
- symbols with missing 1m bars above 0.5% over the test window are excluded;
- delisted/unavailable symbols are inactive, not replaced manually.

---

### C2-2 — Add true cross-sectional features

Add feature groups:

- return rank 15m, 1h, 4h, 24h;
- volatility-adjusted return rank;
- relative return vs BTCUSDT 1h/4h;
- relative return vs ETHUSDT 1h/4h;
- return vs universe median 1h/4h;
- quote volume rank 1h/24h;
- compression rank;
- breakout pressure rank.

---

### C2-3 — Add funding/OI as overlay first, not primary ML input

Reason: funding/OI history may be shorter/incomplete than candle history.

Tasks:

1. Implement `DerivativesOverlayV1` with missing flags.
2. Features:
   - `has_funding`, `funding_rate`, `funding_zscore_30d`, `funding_percentile_30d`, `time_to_next_funding_minutes`;
   - `has_open_interest`, `oi_change_15m`, `oi_change_1h`, `price_oi_interaction`.
3. If missing, use neutral values and set missing flags.
4. Do not train primary ML on funding/OI until at least 20,000 candidate rows with these fields exist.

---

### C2-4 — Add alpha modules instead of adding more retail strategies

Implement exactly these five modules:

1. `RelativeStrengthPullbackModule`
2. `CompressionBreakoutRankedModule`
3. `FailedBreakoutTrapModule`
4. `FundingOISqueezeContinuationModule`
5. `MarketShockRelativeStrengthModule`

Only modules 1–3 may enter initial production research. Modules 4–5 stay experimental until derivatives/live dataset coverage is sufficient.

---

### C2-5 — Improve test execution usability

Observation: `ruff` and `mypy` passed after installing dev dependencies, but full `pytest` did not complete within the available runtime. A later run showed progress to roughly 26% before timeout.

Tasks:

1. Add pytest markers: `unit`, `integration`, `slow`, `dashboard`, `networkless`.
2. Make `uv run pytest -m 'not slow'` complete quickly.
3. Add `make test-fast`, `make test-slow`, `make quality`.
4. Ensure no test depends on external network.

---

## Strong points

- Good safety posture: mainnet gated, instance isolation, prefix ownership, no strategy bypassing risk.
- Good separation of concerns: strategy proposes, risk approves, execution executes.
- Strong documentation culture.
- Database/session model exists.
- Conservative single-symbol backtester handles next-bar entry and intrabar ambiguity.
- Dashboard and experiment infrastructure are mature for a research system.
- Risk engine and portfolio risk concepts are directionally correct.
- Existing AGENTS.md is honest about no validated edge.

---

## Main refactoring roadmap

### Phase R1 — Safety and packaging cleanup

Fix secret leakage and package export hygiene.

### Phase R2 — Backtest correctness

Fix multi-symbol timing and timestamp alignment before trusting any new result.

### Phase R3 — Candidate event dataset

Generate and persist all candidates, not only executed trades.

### Phase R4 — Scoring engine

Implement deterministic rules score + ranked selection.

### Phase R5 — RegimeRouterV2

Replace hard-label detector with score/hysteresis/transition architecture.

### Phase R6 — ML signal quality model

Train on candidate rows to predict expected R / positive R / stop-first.

### Phase R7 — ML regime confidence model

Add auxiliary ML confidence to regime router, not master control.

### Phase R8 — Alpha modules

Implement and test 3 production-research alpha modules first; keep 2 experimental.

### Phase R9 — Promotion gates update

Require top-score bucket outperformance, router value added, and first-valid baseline comparison before demo.

---

## Do not do yet

- Do not build mainnet adapter.
- Do not promote any existing directional strategy.
- Do not add neural nets/LSTM/transformers.
- Do not use ML to generate raw trades.
- Do not optimize many strategy parameters before fixing candidate dataset and timing.
- Do not trust old multi-symbol reports until the same-bar entry issue is fixed.
