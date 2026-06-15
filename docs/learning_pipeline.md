# Learning Pipeline (Opus) — Phase 16

> **Claude Opus implementation.** Status: **controlled offline ML trade-quality filter
> implemented (Phase 16).** ML is a **filter**, not a strategy. No unrestricted online
> learning; the live model/config must not self-modify during trading; ML may only
> **approve/reject** rule-based candidate trades while the deterministic risk engine
> retains final authority. **No model is approved for demo/live.**

## What ML is allowed / forbidden to do

**Allowed:** classify a candidate as accept/reject, score candidate quality, estimate
P(reaches target before stop), estimate expected future R after costs, log its
confidence, and support offline champion/challenger evaluation.

**Forbidden:** generating buy/sell signals, creating/sizing trades, moving stops or risk
limits, overriding emergency stop / loss limits / symbol pause / strategy disable /
mainnet gates, bypassing the strategy router or risk engine, online/self-learning during
trading, and automatic model promotion.

## The MLTradeQualityFilter (`ml/`)

Flow: `strategy router → strategy candidate → ML filter → risk engine (final authority)
→ execution`. Even an ML-approved candidate must still pass every deterministic risk
check.

- **Dataset (`ml/dataset.py`):** `build_candidates(...)` produces **one row per candidate
  trade** (not per candle) by realizing each candidate with the **conservative**
  backtester (next-bar fills, stop-first intrabar ambiguity, after-cost R) and pairing it
  with the strategy's **decision-time** feature snapshot. Features are decision-time only
  (no look-ahead, test-enforced); labels are the realized future outcome.
- **Labels:** binary `label = 1` iff the candidate reached its target before its stop (a
  `take_profit` exit) — **conservative**: an ambiguous candle resolves to `stop_loss`, so
  it is never silently a win. Regression label `future_r` = realized R after costs.
  `LABEL_DEF_VERSION` is recorded.
- **Features (`FEATURE_SET_VERSION`):** a canonical, ordered numeric vector (side,
  planned RR, ATR, realized vol, trend strength, stretch/expansion/pullback, body/close
  location, volume z, spread bps, stop %, expected move, regime one-hot). Missing keys are
  0-filled; **no** outcome-derived inputs.
- **Split (`ml/split.py`):** chronological **60/20/20** train/validation/test — never
  shuffled; the test segment is the most recent data and is never tuned on.
- **Models (`ml/model.py`):** pure-Python, dependency-free, **offline-trained**:
  `BaselineHeuristicModel` (untrained transparent default/fallback) and
  `LogisticRegressionModel` (deterministic gradient descent, `fit()` offline only). No
  `partial_fit`/online path exists.
- **Evaluation (`ml/evaluation.py`):** per-split precision/recall/accuracy/FPR/FNR/ROC-AUC
  + confusion matrix, label distribution, average future R for accepted vs rejected,
  expectancy in R for accepted, net expectancy, and test breakdowns by strategy/regime/side.
- **Filter (`ml/filter.py`):** `MLTradeQualityFilter.evaluate(features)` →
  `FilterDecision` (approved, score, threshold, model name/version, feature-set version,
  reason codes, feature snapshot, `bot_instance_id`). **Safe fallback:** no model →
  **reject** (`model_unavailable`) unless an explicit research bypass is configured for a
  research mode; never a silent approve on failure. It returns a decision, **not** a
  trade/order, and imports no exchange/execution/risk module.
- **Offline research:** `scripts/train_ml_filter.py` builds → splits → trains → prints the
  evaluation report. Training never runs in paper/demo/live.

## Champion / challenger + model registry (`ml/registry.py`, `strategies/registry.py`)

Models carry a `ModelStatus` (`candidate`, `challenger`, `approved_for_shadow`,
`approved_for_demo`, `approved_for_mainnet`, `rejected`, `disabled`) and metadata
(`feature_set_version`, `label_def_version`, dataset version, training/validation/test
periods, metrics). A status → trading-modes policy (`modes_for_model_status`) is
conservative: `candidate`/`challenger` permit **backtest only**; demo/live require an
explicit `approved_*` status. `default_model_registry()` registers only the untrained
baseline as a `candidate`. **No model is approved for demo/live in this phase**, and
promotion (advancing the status) is a manual, gated, offline decision against
`docs/validation_gates.md` — never automatic, never P&L-triggered.

> **No edge is claimed.** A positive cost-adjusted out-of-sample expectancy for the
> *accepted* group is the bar; the reports state it honestly (and on synthetic fixtures
> the metrics are artifacts, not edge). The strategy-side champion/challenger metadata
> (below) is the companion bookkeeping.

## Champion / challenger foundation (Phase 14)

The Phase 14 strategy registry (`strategies/registry.py`) seeds the metadata this
pipeline will build on — **no ML, no automatic promotion**, just the bookkeeping:

- Each `StrategyEntry` carries `validation_status` (`planned … backtest_only …
  paper_candidate … shadow_candidate … demo_candidate … approved_for_demo …
  approved_for_mainnet … disabled / rejected`), `is_champion`, `is_challenger`, and
  `promotion_blocked_reason`.
- The router selects only validated, regime-eligible strategies for a given trading mode
  and **rejects challengers** that a mode does not permit (reason `mode_not_approved`),
  so a challenger can run in backtest while staying out of demo/live.
- **Promotion = advancing `validation_status` after manual review** against
  `docs/validation_gates.md`; it is never automatic and never P&L-triggered.

**Planned (not yet built):** per-symbol single-champion enforcement, a
`last_validation_report_id` link, **persisted** router / ML-filter / validation decisions
(today they are computed on demand and structured-loggable), wiring the ML filter into the
runner between strategy and risk, and richer models (LightGBM/XGBoost) if a dependency is
justified. The three current strategy candidates
(`VolatilityExpansionBreakoutStrategy`, `RegimeTrendContinuationStrategy`, and the
`RangeMeanReversionVWAPStrategy` countertrend challenger) are registered as
`backtest_only` challengers with promotion blocked pending Gate A; the ML baseline model
is a `candidate` (backtest only).
