# Strategy Contract (Opus) — Phases 4, 11, 12, 13, 14, 15

> **Claude Opus implementation.** Status: **interface + baseline strategy (Phase 4),
> regime detection (Phase 11), three candidates —
> `VolatilityExpansionBreakoutStrategy` (Phase 12), `RegimeTrendContinuationStrategy`
> (Phase 13), and `RangeMeanReversionVWAPStrategy` (Phase 15) — and the registry/router
> (Phase 14). All three candidates are DISABLED for demo/live by default.** Strategies
> **propose**; they never size risk, place orders, or contact an exchange. The
> deterministic risk engine has final authority.

## Interface

`crypto_trading_bot.strategies.base`:

```python
class Strategy(ABC):
    name: str
    version: str                                      # strategy version (recorded on trades)
    def params(self) -> dict[str, str]: ...           # tunable params (config-version + sensitivity)
    @property
    def warmup(self) -> int: ...                      # candles needed before signals
    def evaluate(self, history: Sequence[Kline]) -> Signal: ...
```

`version` and `params()` feed the deterministic **config version** recorded on every
backtest trade/result (`backtest/versioning.py`), so results are attributable to an
exact configuration and tested configs can be tracked (overfitting hygiene).
`Strategy.config_hash()` is a standalone 16-hex hash over name + version + `params()`
(a per-strategy config version, independent of the cost model). `Strategy.enabled_for_live`
is `False` for every strategy by default — the Phase 14 router will enforce it; until
then it is the declarative contract and only flips to `True` after the validation gates.

- `history` is ordered oldest→newest and ends at the **current closed candle**.
- `evaluate` must be **deterministic** (same history ⇒ same `Signal`) and must not
  look ahead.
- A `Signal` is a proposal: `type` (`long` / `short` / `flat`), absolute
  `stop_loss` and `take_profit` for entries, and a `rationale`. Optional metadata
  fields let execution-aware strategies attach an **explainable** decision to *both*
  entry and no-trade signals.

```python
@dataclass(frozen=True)
class Signal:
    type: SignalType                       # long | short | flat
    stop_loss: Decimal | None
    take_profit: Decimal | None
    rationale: str
    reason_codes: tuple[str, ...]          # why (entry gates passed / no-trade reason)
    features: Mapping[str, float | None]   # decision-time feature snapshot
    regime: str | None                     # MarketRegime observed at the decision bar
    expected_move: Decimal | None          # target distance as a fraction of entry
    planned_rr: Decimal | None             # planned reward/risk
```

A no-trade outcome is an **explicit** `flat` signal carrying `reason_codes` + a feature
snapshot (`strategies.base.no_trade(...)`), never a silent "do nothing". The strategy
proposes; the backtest engine (and the deterministic risk engine which has **final
authority**) decides sizing and execution. Strategies do **not** size positions or
place orders. The `RejectReason` catalogue in `domain.enums` remains the shared
rejection vocabulary for the risk engine.

## Baseline strategy

`MovingAverageTrendPullback` (`strategies/baseline.py`) — a **baseline for system
validation only**, deliberately simple and easy to inspect:

- **Trend filter:** fast SMA vs slow SMA (uptrend if fast > slow).
- **Pullback entry (long):** in an uptrend, enter long when the latest close dips
  to/under the fast SMA. Short is the mirror image (optional via `allow_short`).
- **Stop/target:** fixed fractional stop (`stop_pct`) and a target at `reward_rr` ×
  the stop distance.

> This baseline is **not tuned for profitability** and **positive backtest results
> do not imply a live edge.** It exists to exercise the backtest framework.

## Execution semantics in the backtester

- A signal computed on the close of bar *i* is executed at the **open of bar i+1**
  (no lookahead).
- Only one position at a time; no pyramiding, averaging, or reversal.
- Exits are by stop, target, optional time limit, or end-of-data.
- **Intrabar ambiguity:** if a candle touches both the stop and the target, the
  order is unknown, so the engine assumes the **stop filled first** (worst case)
  and flags the trade `ambiguous`. There is **no** target-first assumption. See
  [`data_model.md`](data_model.md) and [`architecture.md`](architecture.md).

## Cost & measurement assumptions (Phase 10)

- **Costs are explicit and configurable** (`ConservativeCostModel.from_bps`): maker
  fee, taker fee, spread (bps), slippage (bps), and an optional **funding** estimate
  (bps per 8h). All adjustments are **adverse** (never favorable).
- **Net P&L** = gross − fees − spread − slippage − **funding**. Expectancy and
  reports are computed **after** these estimated costs.
- **Funding** is conservatively pro-rated over holding time and modeled as a cost
  regardless of direction (direction is unknown in a backtest); default 0 until set.
- **R multiple** = `net_pnl / initial_risk_at_stop` — **never** from gross P&L or
  arbitrary notional. If risk-at-stop is invalid, R is reported as **unavailable**
  (`null`) and excluded from average-R.
- **Exit reasons** include `stop_loss`, `take_profit`, `time_exit`, `signal_exit`,
  `end_of_data` (and `order_not_filled`/`order_timeout`, reserved for limit/timeout
  fill models — **planned**). Conservative stop-first ambiguity = `stop_loss` +
  `ambiguous=True`.
- **Validation foundations:** chronological in-sample/out-of-sample split and
  expanding walk-forward (never shuffled); a parameter-sensitivity grid (a
  diagnostic, **not** an optimizer); breakdowns by side/strategy/version/session.
  `by_regime` is populated as of Phase 11 (regime tagged at the decision bar).

> **OHLCV limitations** remain: realistic 1m fills need spread/bid-ask/trades/order-
> book data beyond OHLCV. Positive backtests do **not** prove live profitability, and
> a strategy is never enabled for demo/live by default.

## Market regimes (Phase 11)

The rule-based `RegimeDetector` (`features/regime.py`) classifies market state from
OHLCV only and **classifies/explains — it never places orders or overrides the risk
engine**. It is deterministic and **no-look-ahead**: a classification uses only the
candle slice passed to it, so appending future candles never changes a past label.
Empty / sub-`min_bars` history fails safe to a non-tradeable `no_trade`
(`insufficient_data`).

| Regime | Tradeable | Meaning |
| --- | --- | --- |
| `trend_up` / `trend_down` | yes | SMA-fast vs SMA-slow separation beyond `trend_threshold` |
| `range` | yes | directionless (`|trend|` small) with bounded realized vol |
| `volatility_expansion` | yes | current bar range ≫ recent average (`expansion_ratio`) |
| `volatility_compression` | yes | very low ATR% or narrowing range |
| `high_volatility_chop_no_trade` | no | high vol + weak direction + large wicks |
| `low_liquidity_no_trade` | no | recent mean volume at/below the floor |
| `abnormal_market_no_trade` | no | extreme one-bar gap (worst case) |
| `no_trade` | no | warmup / insufficient data / no confident classification |

`MarketRegime.is_tradeable` expresses the gate. A `RegimeSnapshot` carries the regime,
`is_tradeable`, `reason_codes`, and the full analytical `features` dict (returns,
realized vol, ATR/ATR%, range ratio, trend strength, EMA slope, body/wick ratio, volume
z-score, recent mean volume). Features are floats (analytical, not money); thresholds
are explicit, round, documented defaults — **not** tuned on any sample.

> **Planned regime inputs (not yet implemented):** spread bps, VWAP distance, funding
> proximity, and order-book/liquidity depth. Liquidity currently uses a volume floor
> only. Regime detection labels records; a regime-gated **strategy router** is Phase 14.

## VolatilityExpansionBreakoutStrategy (Phase 12)

The first serious algorithmic candidate — **not** a naive high/low break. Concept:

    compression → expansion → directional confirmation → execution/cost filter → propose

`strategies/volatility_breakout.py` (`name="vol_expansion_breakout"`, `version="0.1.0"`,
`enabled_for_live=False`). Deterministic, no-look-ahead (uses only the passed history
slice), warmup ≈ 43 bars. It classifies regime itself (Phase 11 detector, same slice)
for eligibility and emits reason codes + a feature snapshot on **every** outcome.

**Regime eligibility** — allowed: `volatility_expansion` (either side), `trend_up`
(long only), `trend_down` (short only). Blocked: `range`, `volatility_compression`
(watchlist only — never enter), and all `*_no_trade` / `no_trade` regimes.

**Gates (in order; the first failure is the decisive no-trade reason):**

| # | Gate | Rule (defaults — round, **not** tuned) | No-trade reason |
| --- | --- | --- | --- |
| 0 | warmup | `len(history) >= warmup` | `insufficient_warmup` |
| 1 | compression | box ATR / prior-baseline ATR ≤ `0.85` **and** box span/price ≤ `3%` | `no_compression` |
| 2 | breakout | **close** breaks the 20-bar box high/low (not wick) | `no_breakout` |
| 3 | side enabled | `allow_long` / `allow_short` | `long_disabled` / `short_disabled` |
| 4 | regime | regime ∈ allowed-for-side | `blocked_regime` |
| 5 | expansion | breakout-bar TR ≥ `1.5×` box ATR **and** realized-vol ratio ≥ `1.15` | `insufficient_volatility_expansion` |
| 6 | direction | body/range ≥ `0.5`, close location ≥ `0.6`, non-conflicting HTF slope | `weak_directional_confirmation` |
| 7 | stop | risk = `1.0×` ATR; stop %∈ [`0.2%`, `5%`] | `stop_distance_invalid` |
| 8 | spread | `spread_bps ≤ max_spread_bps` (`8`) | `spread_too_high` |
| 9 | expected move | `expected_move ≥ 0.3%` | `expected_move_too_small` |
| 10 | cost buffer | `expected_move ≥ 2× round-trip cost` (fee+spread+slippage) | `cost_buffer_not_met` |

**Stop/target** are volatility-scaled: `risk = stop_atr_mult × ATR`,
`target = target_rr × risk` (default planned RR = 2.0). An ATR-based stop on a fresh
expansion sits a volatility-appropriate distance from entry; chasing the box edge gives
an absurd RR, so it is deliberately avoided. The backtester still resolves same-candle
stop+target conflicts to the **stop** (worst case) and flags `ambiguous`.

**Known limitations (planned):** single-timeframe input only — the "15m/1h slope" is a
long-lookback slope on the *same* series (true higher-timeframe data is planned); live
spread bps, order-book/liquidity depth, and a funding estimate are not yet wired in
(cost inputs are conservative config values). Volume z-score is computed but not a hard
gate. Thresholds are documented defaults, **not** sample-tuned.

**Before demo/live:** must pass the gates in `docs/validation_gates.md` (cost-adjusted
positive expectancy out-of-sample, parameter-sensitivity robustness, regime/session
breakdowns). `enabled_for_live` stays `False` until then. Backtest it via
`scripts/run_backtest.py --strategy vol_breakout`.

## RegimeTrendContinuationStrategy (Phase 13)

The second serious candidate — **not** a discretionary EMA-pullback. Concept:

    confirmed trend regime → statistically valid pullback → continuation trigger
    → execution/cost filter → propose

`strategies/trend_continuation.py` (`name="regime_trend_continuation"`,
`version="0.1.0"`, `enabled_for_live=False`). Deterministic, no-look-ahead, warmup
≈ 42 bars. **Strict regime-derived side:** the candidate side comes *from the regime* —
`trend_up` → long only, `trend_down` → short only — so a long is never produced in a
downtrend and a short never in an uptrend. Emits reason codes + a feature snapshot on
**every** outcome.

**Regime eligibility** — allowed: `trend_up` (long), `trend_down` (short). Blocked:
`range`, `volatility_compression`, and all `*_no_trade` / `no_trade` regimes
(`high_volatility_chop_no_trade` reports the dedicated `high_volatility_chop` reason).

**Gates (in order; the first failure is the decisive no-trade reason):**

| # | Gate | Rule (defaults — round, **not** tuned) | No-trade reason |
| --- | --- | --- | --- |
| 0 | warmup / data | `len ≥ warmup`; ATR > 0 | `insufficient_warmup` / `missing_required_data` |
| 1 | regime | not chop, regime ∈ {`trend_up`,`trend_down`} | `high_volatility_chop` / `blocked_regime` |
| 2 | side enabled | required side (from regime) allowed | `wrong_side_for_regime` |
| 3 | trend confirm | mid-slope sign, 1h-slope sign, price vs long mean | `trend_not_confirmed` |
| 4 | instability | realized vol ≤ `chop_vol_max` | `high_volatility_chop` |
| 5 | pullback | retracement depth ∈ [`0.5`, `1.5`] ATR | `pullback_too_shallow` / `pullback_too_deep` |
| 6 | continuation | strong close in trend dir, breaks pullback structure, reclaims short mean | `continuation_not_confirmed` |
| 7 | exhaustion | close not > `2.5` ATR beyond short mean | `trend_exhaustion_detected` |
| 8 | stop | structural stop (pullback extreme ± buffer); stop %∈ [`0.2%`,`5%`] | `stop_distance_invalid` |
| 9 | spread / cost | `spread ≤ max`; move ≥ `0.3%`; move ≥ `2×` round-trip cost | `spread_too_high` / `expected_move_too_small` / `cost_buffer_not_met` |

**Pullback measurement** is the *retracement* of the trend leg, **excluding** the
current continuation bar: the leg swing extreme comes from bars *before* the pullback
window, the pullback extreme from the window itself, normalized by an ATR that also
**excludes** the current bar (so the trigger bar's size never changes whether the prior
pullback was "valid depth"). A clean, uninterrupted trend therefore reads as
*too-shallow* (no retracement), not deep.

**Stop/target:** structural stop just beyond the pullback swing extreme
(`pullback_low − buffer·ATR` for longs), target at `target_rr × risk` (planned RR 1.5).
The backtester still resolves same-candle stop+target conflicts to the **stop**.

**Known limitations (planned):** single-timeframe input only — "15m/1h slope" are
medium/long-lookback slopes on the *same* series; VWAP distance, true higher-timeframe
data, live spread bps, order-book/liquidity depth, and a funding estimate are not yet
wired in. Volume confirmation (`volume_ratio`) is computed but not a hard gate.
Thresholds are documented defaults, **not** sample-tuned. Backtest via
`scripts/run_backtest.py --strategy trend_continuation`; `enabled_for_live` stays
`False` until the validation gates pass.

## RangeMeanReversionVWAPStrategy (Phase 15) — disabled-by-default challenger

The third candidate and first *countertrend* one — implemented **only** to test whether
ETHUSDT has a cost-aware mean-reversion edge in range/low-trend regimes. Concept:

    range regime → price stretched from VWAP/mean → failed continuation (rejection)
    → bounded revert toward VWAP → execution/cost filter → propose

`strategies/mean_reversion.py` (`name="range_mean_reversion_vwap"`, `version="0.1.0"`,
`enabled_for_live=False`). Deterministic, no-look-ahead, warmup ≈ 23 bars. Registered as
a **`backtest_only` challenger** (`is_challenger=True`, `allowed_regimes={"range"}`) so
the router keeps it out of paper/shadow/demo/live.

**Regime eligibility** — allowed: `range` only. Blocked: `trend_up`/`trend_down`
(`trend_regime_blocked`), `volatility_expansion` (`volatility_expansion_blocked`), and
`volatility_compression` / all `*_no_trade` / `no_trade` (`blocked_regime`). A short is
never produced because price is high in an uptrend, nor a long because price is low in a
downtrend.

**Hard prohibitions (constitutional — there is deliberately no code for any, and a test
asserts their absence):** no averaging down, no martingale, no grid escalation, no adding
to a losing position, no leverage escalation after a loss, no automatic recovery. The
strategy is **stateless** and proposes a **single bounded** trade per setup; the risk
engine sizes/approves it.

**Gates (in order; the first failure is the decisive no-trade reason):**

| # | Gate | Rule (defaults — round, **not** tuned) | No-trade reason |
| --- | --- | --- | --- |
| 0 | warmup / data | `len ≥ warmup`; ATR > 0; VWAP > 0 | `insufficient_warmup` / `missing_required_data` / `vwap_or_mean_unavailable` |
| 1 | regime | `range` only | `trend_regime_blocked` / `volatility_expansion_blocked` / `blocked_regime` |
| 2 | stretch | extreme deviation from VWAP ≥ `0.8` ATR (side from close vs VWAP) | `deviation_too_small` |
| 3 | trend strength | `|sma_fast−sma_slow|/price ≤ 0.004` | `trend_strength_too_high` |
| 4 | rejection | poke to a new extreme, close in the upper/lower `0.5` of the bar, wick ≥ `0.4` | `failed_reversal_not_confirmed` |
| 5 | stop | hard stop beyond the rejection extreme; stop %∈ [`0.2%`,`5%`]; target = VWAP, RR ≥ `1.0` | `stop_distance_invalid` / `risk_reward_invalid` |
| 6 | spread / cost | `spread ≤ max`; move ≥ `0.3%`; move ≥ `2×` round-trip cost | `spread_too_high` / `expected_move_too_small` / `cost_buffer_not_met` |

**VWAP/mean:** a *rolling* volume-weighted average over `vwap_window` bars; when volume
is unavailable it falls back to a rolling mean (explicit, flagged `vwap_available=0`).
The stretch is measured at the rejection **extreme** (low for long / high for short),
ATR-normalized with an ATR that **excludes the current bar** (so the spike bar's own size
doesn't shrink the measured stretch).

**Known limitations (planned):** rolling-window VWAP (not session-anchored), no
band/Keltner deviation, live spread bps, order-book/liquidity depth, or funding estimate;
volume z-score is computed but not a hard gate. Thresholds are documented defaults, **not**
sample-tuned. Backtest via `scripts/run_backtest.py --strategy mean_reversion`.

## Strategy registry & router (Phase 14)

The `strategies/registry.py` registry holds per-strategy metadata — `version`,
`config_version` (`config_hash()`), `enabled`, `enabled_for_live`, `validation_status`
(`planned … approved_for_mainnet … disabled/rejected`), allowed/blocked regimes, allowed
trading modes, symbols, `priority`, and `is_champion`/`is_challenger`. `strategies/router.py`
selects **at most one** eligible strategy for the current regime/symbol/trading-mode and
returns an explainable `RouterDecision` (candidate / eligible / rejected with reason
codes, chosen strategy + versions, or a `no_trade_reason`).

The router is the **enforcement point** for "disabled for demo/live by default": a
strategy reaches `bybit_demo` only with `validation_status = approved_for_demo` **and**
`enabled_for_live = True`; `live_mainnet` only with `approved_for_mainnet` **and**
`enabled_for_live` (and the separate mainnet hard gates elsewhere). All three candidates
above (Phases 12/13/15) are registered as `backtest_only` challengers, so the router
keeps them out of paper/shadow/demo/live. The router **selects only** — it never sizes
risk, places orders, or contacts an exchange; the deterministic risk engine remains the
final authority on any selected proposal. See `docs/validation_gates.md`.

## ML trade-quality filter (Phase 16)

An optional, **offline-trained** filter may sit between a strategy candidate and the risk
engine: `router → strategy candidate → ML filter → risk engine → execution`. The filter
only **approves/rejects** a candidate (it never generates signals, sizes trades, moves
stops, bypasses the router/risk engine, or contacts an exchange), and even an approved
candidate must still pass the full deterministic risk gate. No model is approved for
demo/live by default. See `docs/learning_pipeline.md` for the dataset/labels/splits/model
registry and safe-fallback rules.

## Out of scope (Phases 4 / 10 / 12 / 13 / 14 / 15 / 16)

No paper/shadow/demo/live enablement of the candidate strategies by default, no Bybit
private API, no order placement from strategy/router/ML code, no ML-generated signals, no
online learning, and no model approved for demo/live. The ML filter does not change the
existing single-strategy runner; router/ML-decision persistence is **planned**. The risk
engine remains the final authority; mainnet remains disabled.
