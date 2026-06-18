# Funding / Basis Carry

A research direction adopted after directional OHLCV strategies failed Gate A: every
candidate's gross edge covered only 2–31% of the ~17 bps round-trip cost wall (fees are
~65% of that cost). Carry sidesteps the directional cost wall entirely — it does not try
to predict price; it harvests the perpetual **funding** stream while holding a
**delta-neutral** position.

## The idea

Bybit USDT-perps settle funding every 8h. When funding is **positive**, longs pay shorts;
when **negative**, shorts pay longs. A delta-neutral carry holds:

* **short perp** + **long spot** (collects funding when funding is positive), or the reverse.

The spot leg cancels price direction, so P&L is dominated by the funding collected rather
than by where ETH goes. The open question this slice answers is the same one Gate A asks of
directional strategies: **is there a net-positive edge after costs, before we build any
execution?**

## Slice 1 — prove the edge (implemented)

This is the "Gate A for carry". It is research/measurement only — it places no orders and
is **not** authorization to trade. Promotion to demo/live still requires the standard
validation gates (`docs/validation_gates.md`).

Components:

* `domain/market_data.py::FundingRate` — normalized, immutable, UTC funding settlement.
* `exchange/bybit/public.py::BybitPublicMarketData.fetch_funding_history` — public
  `/v5/market/funding/history` (no API key), oldest→newest, 200/page.
* `analytics/funding_carry.py::analyze_funding_carry` — pure/deterministic analyzer.
* `scripts/run_funding_carry.py` — paginates real history and prints the report + verdict.

The analyzer models two policies over a funding-rate series, using conservative per-fill
costs (taker 5.5 bps + half-spread 1 bp + slippage 2 bps = 8.5 bps/fill):

* **static short-perp** — open once, hold; collects `Σ rate` (loses when funding is
  negative). One-time `setup_cost` = open+close both legs (4 fills). The headline
  `static_net_annualized` amortizes that setup over the actual hold window, so short
  windows are correctly penalized. **`edge_positive` is defined as `static_net_annualized
  > 0`.**
* **always-collect ceiling** — flip the perp each time funding changes sign to always be on
  the receiving side; collects `Σ |rate|` minus `flip_cost` (2 fills) per sign change. An
  upper bound, not a recommendation — in practice flips cost far more than they capture.

It also reports `pct_positive`, mean/median rate, and `static_max_drawdown` (worst adverse
run of the cumulative funding curve).

### What it does NOT yet model (so a positive verdict is necessary, not sufficient)

* spot-perp **basis drift** and the spot leg's own entry/exit P&L (slice 3),
* periodic **rebalancing** costs to stay delta-neutral as price moves,
* margin/borrow costs and capital efficiency of the spot leg,
* execution under portfolio risk (slice 4, demo-first, gated).

A **negative** verdict rules carry out; a **positive** one means proceed to slice 2/3.

## Slice 1 result (ETHUSDT, 2021-01-01 → 2026-06-18, 5984 settlements)

```
POSITIVE carry edge: static net annualized = 13.03%/yr
positive settlements = 82.4%
funding drawdown = 0.0198 (1.98% of notional, worst adverse run)
static cumulative funding = 0.7154 (71.5% of notional over 5.46 yr)
always-collect ceiling = NEGATIVE (1001 flips cost more than they capture → do not flip)
```

Reproduce:

```
uv run python scripts/run_funding_carry.py --symbol ETHUSDT --start 2021-01-01T00:00:00Z
```

Interpretation: ETHUSDT funding is positive ~82% of the time and the perp leg's funding
covers its own transaction costs with a large margin (≈13%/yr net of the perp-side setup).
The always-collect ceiling being negative confirms the correct policy is to **hold** the
short perp, not chase sign flips. This is the first positive Gate-A-style edge in the
project. It justifies building slice 3 (spot-perp basis + rebalancing) before any
execution work.

## Slice 3 — basis model (implemented)

Done before slice 2 (persist + dashboard) on purpose: basis was the biggest unmodeled risk
to the headline number, so it gets confirmed before any plumbing is built around it.

The funding edge above is the *perp* leg only. A real carry holds **long spot + short
perp**, which adds a price component the funding check ignores: the **basis**
(`perp - spot`). A 1:1 unit hedge is delta-neutral, so the residual price P&L over a hold
is exactly the change in basis — a short-perp/long-spot position earns
`(basis_entry - basis_exit) / entry_perp` (it profits when the perp premium **converges**,
loses when it **widens**).

Components:

* `analytics/basis_carry.py` — pure analyzer `analyze_basis_carry` + `build_basis_points`
  (aligns funding settlements with perp & spot closes at the settlement timestamp).
* `scripts/run_basis_carry.py` — fetches public funding + perp (linear) and spot 1h klines,
  aligns, and reports the full net yield with a **basis-stress** case.

It reports total net yield = `funding + basis convergence - setup - rebalancing`, basis
statistics (entry/exit/mean/vol/min/max bps, % positive), and a **stress** case that forces
the exit at the worst (highest) basis seen in the window. `rebalance_drag` is a *modeled
estimate* of re-hedge / margin-maintenance cost (default weekly re-trade of 5% of notional),
**not** a delta-rebalancing requirement — a unit hedge needs none. Margin/borrow financing
and liquidation top-ups are still unmodeled (slice 4 / live concerns).

### Slice 3 result (ETHUSDT, 2021-07-05 → 2026-06-18, 5427 aligned settlements)

```
Basis carry SURVIVES base / SURVIVES stress
total net annualized = 7.11%/yr  =  funding 7.63%  +  basis -0.01%  -  rebalance 0.44%
stress net (forced exit at worst basis) = 7.00%/yr
mean basis = -2.65 bps  (entry -7.77, exit -4.06; min -171.9, max +30.4; 21% positive)
```

Reproduce:

```
uv run python scripts/run_basis_carry.py --symbol ETHUSDT --start 2021-01-01T00:00:00Z
```

Interpretation — **the spot leg does not erode the edge.** Basis contributes ≈0%/yr: ETH
perp tracks spot tightly (mean basis -2.65 bps, i.e. the perp trades a hair *below* spot on
average), and the worst-case forced exit at the richest basis (+30 bps) only knocks the
yield from 7.11% to 7.00%/yr — negligible against years of funding. The verdict survives.

One honest caveat on the headline number: funding here is **7.63%/yr**, down from slice 1's
13%. That drop is **not** basis — it is the **window**. Bybit *spot* ETHUSDT klines only
begin mid-2021, so alignment excludes the very-high-funding first half of 2021 that slice 1
included. On the matched window the funding edge is ~7.6%/yr and basis takes essentially
nothing off it. Still unmodeled: margin/borrow financing, capital efficiency (the spot leg
ties up capital; the perp leg needs maintenance margin), and exchange-specific borrow rates.

## Slice 2 — persistence + dashboard (implemented)

The research above is now durable and visible:

* `db/models.py::FundingRateRecord` (`funding_rates`) — public settlements, upserted by the
  natural key `(exchange, symbol, funding_time)`, mirroring `market_klines`.
* `db/models.py::CarryReport` (`carry_reports`) — one row per run, `report_type` of
  `"funding"` or `"basis"`, headline columns (net annualized, stress, edge flags, window)
  plus the full analyzer `report` JSON. Migration `0006_funding_and_carry`.
* `db/repositories.py` — `FundingRateRepository.upsert`, `CarryReportRepository.latest`.
* `analytics/carry_persistence.py::store_carry_report` — upserts the settlements + stores one
  carry report (kept out of the pure analyzers because it does I/O).
* Both `scripts/run_funding_carry.py` and `scripts/run_basis_carry.py` store by default
  (`--no-store` to skip the DB); they print the new `run_id`.
* Dashboard: read-only `GET /carry` + a "Funding / basis carry" panel in `index.html`.

Like Gate A, a stored row is **research evidence, never an authorization** — a positive
`edge_positive` does not enable carry for paper/demo/live.

## Slice 4a — financing / cost-of-capital model (implemented)

The notional-based net yield above is **necessary but flattering**: a delta-neutral carry
ties up more than one notional of capital — you buy the spot leg outright **and** must keep
margin against the short perp so it is not liquidated. The honest sizing question is *return
on deployed capital vs. the risk-free alternative*, since the same USDT could earn a near
risk-free yield with no execution risk.

`analytics/carry_financing.py::apply_financing` converts a `BasisCarryReport` into an
`AllInCarryReport`:

* `capital_multiple = spot_capital_fraction + perp_margin_fraction` (default 1.0 + 0.5 = 1.5),
* `return_on_capital = notional net yield / capital_multiple`,
* `excess_over_risk_free = return_on_capital - risk_free_apr` (default 4%/yr),
* `edge_survives_financing` = excess > 0 (and a stress variant).

`asset_borrow_apr` (default 0) covers the **reverse** carry only. `run_basis_carry.py` applies
this by default (`--risk-free-apr`, `--perp-margin-fraction`, `--asset-borrow-apr`) and stores
the block in the carry report JSON under `all_in`; the dashboard panel shows return-on-capital
and excess-vs-risk-free.

### Slice 4a result (ETHUSDT, same window, default assumptions)

```
All-in SURVIVES financing: return on capital = 4.74%/yr  (capital 1.50x notional)
excess over 4.0% risk-free = 0.74%/yr   (stress 0.67%/yr)
```

**This is the sobering, decision-relevant number.** On notional the carry looks like ~7%/yr,
but on *deployed capital* it is ~4.7%/yr, only **+0.74%/yr over a 4% risk-free rate** — and the
margin is thin and assumption-sensitive: a fuller 2× capital buffer (`--perp-margin-fraction 1.0`)
or a 6% risk-free rate flips the verdict negative. So the carry edge is real but **marginal**:
it beats cash only modestly, under favorable margin/rate assumptions, for ETHUSDT alone.

## Any Bybit symbol + multi-symbol scan

All three carry tools work for **any** Bybit USDT-perp symbol, not just ETHUSDT — pass
`--symbol BTCUSDT` (etc.). Paginated public fetches live in one shared, tested place
(`data/carry_fetch.py`: `fetch_all_funding`, `fetch_all_klines`) with rate-limit backoff and
inter-page pacing so multi-symbol runs do not trip Bybit's public API limit.

`scripts/run_carry_scan.py` ranks a basket in one call — funding-only by default, or the full
basis + financing pipeline with `--basis`:

```
uv run python scripts/run_carry_scan.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --basis --pace 0.4
```

Early cross-symbol reading (2023→now): BTCUSDT lands in the same place as ETH — funding
~7.6%/yr, on-capital ~4.8%/yr, excess **~+0.8%/yr** over a 4% risk-free. The majors cluster
near the same thin excess; whether a *basket* (including higher-funding alts) clears the hurdle
with real margin is exactly what the scan is for, and is the input to the slice-4b decision.

## Slice 4b (part 1) — carry strategy contract (implemented)

`strategies/carry.py::FundingCarryStrategy` is the carry analog of the directional strategy
contracts (Phases 12/13): deterministic, no I/O, **`enabled_for_live = False`**, proposes
only. It does **not** use the single-leg `Signal` shape (carry is two-leg, delta-neutral, held
for funding with no price stop/target); instead it returns a `CarryProposal`:

* `CarryAction` — `open_carry` / `hold` / `unwind` / `no_trade`,
* `CarryLeg` — `short_perp_long_spot` (positive funding) or `long_perp_short_spot` (negative;
  needs borrow, **off by default**),
* reason codes + a feature snapshot on every decision.

Given a `CarryState` (trailing funding window, current basis bps, whether a position is open)
it **reuses the validated `analyze_funding_carry` math** so the strategy and the research agree
by construction. It keys off the *sustainable gross* annualized funding (not the
window-amortized net, which understates a held position) and applies inspectable thresholds
(`CarryStrategyConfig`): open only above a hurdle with enough positive-funding share and a tight
enough basis; hold while the edge is intact; unwind when the edge decays below the close hurdle
or the basis blows out; and unwind defensively if data becomes unusable while holding.

This is *propose-only*; it is wired to paper execution in part 2 (below).

## Slice 4b (part 2) — paper carry execution (implemented)

The carry is now wired to **paper execution**, preserving the authority chain *strategy
proposes → deterministic risk approves → broker executes*:

* `RiskEngine.evaluate_carry()` — the risk engine gained a carry path. It reuses **every**
  shared runtime/portfolio gate (emergency stop, mainnet, trading disabled, paused,
  disconnected, stale, symbol/strategy disabled, spread, loss/drawdown/exposure) via a single
  `_common_gates` helper, and sizes a carry by deploying a conservative fraction of equity as
  perp notional (`carry_capital_pct`, capped by leverage), requiring the tied-up capital
  (`notional × carry_capital_multiple`) to fit the balance. It does **not** apply the
  directional stop/risk-at-stop checks (a carry has no stop). The broker never opens without
  an approved `RiskDecision`.
* `execution/carry.py` — `PaperCarryBroker` holds **at most one** delta-neutral position per
  symbol (the one-position-per-symbol guarantee), accrues funding each settlement, and
  realizes P&L = accrued funding + basis convergence − transaction costs on unwind.
  `CarryRunner` drives a `CarryEvent` stream (funding + perp/spot prices) through
  strategy → risk → broker and returns a `CarryRunResult` (opened/held/unwound, funding
  collected, fees, realized net, rejections by reason). `build_carry_events` aligns funding
  with prices.
* `scripts/run_carry_paper.py` — fetches real Bybit history and runs the chain end-to-end to
  produce a paper track record (Gate B/C evidence).

No real orders are placed; nothing auto-enables. Demo execution (separate subaccount) and,
only after the gates, smallest-size mainnet remain ahead.

## Roadmap

* **Slice 1 (done)** — prove the funding edge after perp-side costs (~7.6–13%/yr by window).
* **Slice 3 (done, taken before slice 2)** — spot-perp basis + two-leg delta-neutral P&L +
  rebalancing drag; basis is negligible, edge survives base and stress (~7.1%/yr net notional).
* **Slice 2 (done)** — persist `FundingRate` + carry/basis reports; read-only dashboard panel.
* **Slice 4a (done)** — financing / cost-of-capital model. All-in ≈ **4.7%/yr on capital,
  +0.74%/yr over risk-free** — real but marginal and assumption-sensitive.
* **Any symbol + scan (done)** — all tools work for any Bybit symbol; `run_carry_scan.py`
  ranks a basket. Cross-symbol: XRP +1.65%, BTC +0.82%, ETH +0.78%, SOL −0.48% excess/yr.
* **Slice 4b part 1 (done)** — `FundingCarryStrategy` contract: propose-only, disabled, reuses
  the validated analyzer math, full reason codes. Not yet wired to execution/risk.
* **Slice 4b part 2 (done)** — `RiskEngine.evaluate_carry` + `PaperCarryBroker` (one position
  per symbol, funding accrual, basis-on-unwind) + `CarryRunner` + `run_carry_paper.py`. Strategy
  proposes, risk approves, paper broker fills.
* **Gate C foundation (done)** — `execution/carry_demo_broker.py::CarryDemoBroker`: two-leg
  demo execution (perp `linear` + spot `spot`) with **no-naked-leg safety** (a failed second
  leg auto-closes the filled first leg), ownership-prefix, idempotency, emergency-stop gating,
  one-position-per-symbol, reduce-only unwind, two-leg flatten, and a simulated-spot fallback
  for demo accounts without spot. Unit-tested against fake clients (no network).
* **Gate C live loop (done)** — `execution/carry_demo_runner.py::CarryDemoRunner`: one
  decision cycle per funding settlement (`step`) driving strategy → `evaluate_carry` →
  `CarryDemoBroker`; on demo the exchange accrues funding automatically. `reconcile()`
  cross-checks both legs against the exchange and asserts they stay **equal-and-opposite**
  (delta-neutral), flagging a naked/drifted leg. Unit-tested vs fake clients.
* **Remaining to actually run Gate C** — demo API creds + a **separate demo subaccount** +
  confirming the demo account has spot enabled (else use the simulated-spot fallback). The
  code path is complete and tested; it just needs credentials and a scheduled caller.
* **Then** — only after the gates: smallest-size mainnet. Nothing auto-enables.
