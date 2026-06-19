# Validation Gates (Opus)

> **Claude Opus implementation.** Status: **partially enforced today.**

**Enforced now:**

- **Safety (Phase 1):** mainnet hard gates, instance-isolation requirements,
  order-ownership prefix checks, dashboard-auth requirements, and the deterministic
  pre-trade entry gates — all covered by `tests/`. See [`safety.md`](safety.md).
- **Data quality (Phase 3):** duplicate, gap, and stale-data detection over stored
  klines (`data/quality.py`), used by `scripts/validate_market_data.py`.
- **Backtest metrics (Phase 4):** deterministic, after-cost performance metrics
  (expectancy, expectancy in R, profit factor, planned vs realized RR, drawdown,
  equity curve) computed from a deterministic, reproducible replay.
- **Risk engine (Phase 5):** the deterministic `risk.RiskEngine` is the **final
  authority** over every trade proposal — risk-at-stop sizing for ~$100, loss/
  drawdown/exposure limits, stop-distance and spread filters, and the full
  `RejectReason` catalogue. Every decision is explainable and tagged
  `bot_instance_id=opus`. See [`safety.md`](safety.md).
- **Paper & shadow (Phase 6):** simulated/theoretical execution behind the risk
  engine. Every decision (accepted/rejected/no-trade) is persisted under
  `bot_instance_id=opus`; rejected trades carry their `RejectReason`; emergency
  stop / pause / stale data block entries; **no real orders** are placed.
- **Dashboard observability (Phase 7):** an authenticated read API surfaces the
  evidence a promotion review needs — net profit, profit factor, expectancy,
  expectancy in R, planned vs realized RR, equity/drawdown curves, trade history
  with filters, decisions, and audit — plus authenticated pause/emergency-stop
  controls. Secrets are never exposed; the dashboard places no orders.
- **Demo execution (Phase 8):** the **Gate C (shadow → Bybit demo)** capability —
  real demo orders behind the risk engine, with order/cancel/flatten, reconciliation,
  idempotent `CBOT_OPUS` client IDs, emergency-stop blocking, and demo/mainnet
  separation. Demo only; foreign-prefix orders are never managed; mainnet stays
  disabled.
- **Execution-aware backtesting (Phase 10):** the evidence **Gate A** needs —
  cost-adjusted net P&L (fees/spread/slippage/funding), expectancy after costs, R =
  net/initial-risk, conservative intrabar handling (no target-first), strategy/config
  versioning, a **chronological** out-of-sample/walk-forward foundation, a
  parameter-sensitivity diagnostic, and per-side/strategy/session/**regime** breakdowns.
- **Automated Gate A runner (`scripts/run_gate_a.py` + `backtest/gate_a.py`):** runs the
  backtest + chronological out-of-sample split for **every** strategy over a historical
  window (default ETHUSDT from 2020-01-01; candles from the DB/download **or** from local
  OHLCV CSV files via `--csv-file`, with `--no-store` for a DB-free run), evaluates a
  deterministic, conservative Gate A
  (sufficient OOS trades, positive OOS net + expectancy-R, profit factor ≥ threshold,
  drawdown within limit — **all** must pass), and **stores** one `gate_a_reports` row per
  strategy. The dashboard surfaces the latest run read-only (`GET /gate-a`). **A stored
  `passed` row is evidence, not authorization:** it never enables a strategy for
  paper/demo/live; promotion remains a manual `validation_status` change after human
  review. On real ETHUSDT data the unvalidated candidates are unlikely to pass — and "no
  promotion" is the correct, safe outcome.
- **Strategy candidates (Phases 12–13, 15):** `VolatilityExpansionBreakoutStrategy`,
  `RegimeTrendContinuationStrategy`, and the `RangeMeanReversionVWAPStrategy` challenger
  are the strategies in this gate pipeline. All are **disabled for demo/live by default**
  (`Strategy.enabled_for_live = False`, `validation_status = backtest_only`,
  `is_challenger`) and may only flip to enabled after **Gate A** evidence shows
  cost-adjusted positive expectancy out-of-sample, robust parameter sensitivity, and
  acceptable regime/session breakdowns — then **Gate B/C** (paper → shadow → demo). No
  backtest result promotes a strategy on its own; promotion is a manual review. The
  mean-reversion challenger is **countertrend** and range-only, so it additionally carries
  the hard prohibitions on averaging down / martingale / grid. Until promoted they run in
  backtest only.
- **Strategy registry & router (Phase 14):** the router is now the machine-enforced gate
  for these promotions. Each strategy carries a `validation_status`
  (`backtest_only … approved_for_demo … approved_for_mainnet`) and the router selects a
  strategy for a trading mode only when its status (and, for demo/live, its own
  `enabled_for_live` flag) permits — otherwise it records a `mode_not_approved` /
  `not_enabled_for_live` rejection. Promotion across a gate therefore means advancing a
  strategy's `validation_status` after manual review; no backtest result advances it
  automatically. The mainnet **hard gates** (environment, acknowledgement, withdrawal-
  disabled keys) remain separate and unchanged — the router enforces the *strategy
  approval* gate, not the mainnet activation gate.
- **ML trade-quality filter (Phase 16):** models have their own gate, parallel to the
  strategy gate. A `ModelStatus` (`candidate → challenger → approved_for_shadow →
  approved_for_demo → approved_for_mainnet`, or `rejected`/`disabled`) maps to the trading
  modes the filter may be active in; `candidate`/`challenger` permit **backtest only**, and
  demo/live require an explicit `approved_*` status. No model is approved for demo/live in
  this phase. Promotion = advancing `ModelStatus` after a manual review of the **offline,
  out-of-sample** evaluation (chronological test split never tuned on), requiring positive
  cost-adjusted expectancy for the accepted group. The ML filter only approves/rejects a
  candidate; an approved candidate still passes the full deterministic risk gate, and ML
  can never bypass the router, risk engine, or mainnet hard gates.

## Backtest as a validation gate (Phase 4)

The backtester is a **framework for validation, not a profitability claim**. It is
deliberately conservative so it never flatters a strategy:

- Net results only — **after fees + spread + slippage** (adverse costs only).
- **No lookahead** — signals fill at the next bar's open.
- **Intrabar stop/target ambiguity** is resolved to the **stop** (worst case) and
  flagged `ambiguous`.
- **Deterministic** — identical output on identical fixture/stored data.

> A positive backtest does **not** prove live profitability. OHLCV backtesting has
> real limitations: realistic 1m execution needs spread, best bid/ask, trades, or
> order-book data beyond OHLCV.

## Carry validation: walk-forward + cost sensitivity

A single full-window `net_annualized > 0` is weak evidence — it can be one fat period, or a thin
edge any honest cost bump erases. `analytics/carry_validation.py` adds the two gates that catch
those, run via `scripts/run_carry_validate.py` (Bybit public funding, no keys, no orders):

- **Walk-forward** (`walk_forward_funding`) — split the settlement series into consecutive
  out-of-sample folds and re-measure the net edge in each. *Robust* = net-positive in ≥70% of
  folds with a positive mean (conservative: each fold pays the full setup cost amortized over its
  own span). This is what kills "it only worked in one quarter."
- **Cost sensitivity** (`cost_sensitivity_funding`) — re-measure net as taker/​spread/​slippage
  scale up; reports the **break-even cost multiple**. (For long holds the one-time setup cost
  amortizes to near-zero, so for funding-only this is rarely binding — the binding risks are
  funding *decay*, caught by walk-forward, and basis/rebalancing, the next layer.)

**Funding-only result (2021→2026, public funding):** ETHUSDT +13.0%/yr with 7/8 folds positive
(worst −0.6%) and BTCUSDT +12.3%/yr with 8/8 folds positive (worst +1.5%) both **PASS** the
funding gate; SOLUSDT (+0.3%/yr, 5/8 folds, one fold −59.8%) **FAILS**. A funding PASS is
necessary, not sufficient.

### All-in walk-forward (the honest profitability number)

`walk_forward_all_in` (run with `scripts/run_carry_validate.py --basis`) repeats the walk-forward
on the **all-in** carry — funding + spot-leg basis − setup − rebalancing, **financed** (÷ the
~1.5× capital actually deployed) and compared to a 4% risk-free hurdle (`apply_financing`). Robust
only if a high fraction of OOS folds beat cash.

**Measured (2021→2026, conservative financing):** the funding edge does **not** survive. ETHUSDT
all-in return on capital is +4.74%/yr — **excess over risk-free only +0.74%/yr, and just 4/8 folds
beat cash** (worst −3.6%); BTCUSDT +4.80%/yr → **+0.80%/yr, 4/8 folds** (worst −3.5%). Both
**FAIL** the walk-forward. The headline +13%/yr funding is almost entirely consumed by the spot
basis and the cost of capital. **Carry is therefore not a validated champion** as modeled — a
marginal, time-unstable edge, correctly rejected before any demo/live promotion.

Constructive next step under study: a **selective** carry (only hold when funding is rich enough
to clear the all-in hurdle, via the strategy's `open_hurdle_annualized`) re-validated through the
`CarryRunner` per fold — does conditioning on rich-funding periods turn a fragile always-on carry
into a robust one, or confirm carry isn't enough? Nothing here enables demo/live.

## Risk engine as the final gate (Phase 5)

Even when a strategy proposes a trade and the backtest looks favorable, the
deterministic risk engine is the **last word** and prefers **no trade** over
violating risk:

- **Risk-at-stop sizing** off *current* equity — anti-martingale (smaller after
  losses, never larger); no compounding, no averaging, no grid, no leverage
  escalation.
- **Hard limits:** daily 3% / weekly 6% / total-drawdown 15% loss caps, max
  consecutive losses, max open positions, max leverage 2×, spread and
  stop-distance bounds.
- **Minimum order size** that would require exceeding the risk budget causes
  **rejection**, never a size increase.
- Mainnet contexts are rejected unless explicitly permitted.

## Planned

Promotion gates between modes (backtest → paper → shadow → demo → mainnet),
walk-forward validation, and champion/challenger acceptance criteria arrive in
later phases. **Phase 6 adds paper/shadow (simulated) only — no demo/live trading,
no Bybit private API, and no real order placement. Bybit demo execution is Phase 8.**
