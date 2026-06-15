# Strategy Contract (Opus) — Phases 4, 11, 12

> **Claude Opus implementation.** Status: **interface + baseline strategy (Phase 4),
> regime detection (Phase 11), and the first serious candidate —
> `VolatilityExpansionBreakoutStrategy` (Phase 12, DISABLED for demo/live by
> default).** Strategies **propose**; they never size risk, place orders, or contact
> an exchange. The deterministic risk engine has final authority.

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

## Out of scope (Phase 4 / Phase 10 / Phase 12)

No paper/shadow/demo/live enablement of `vol_breakout` by default, no Bybit private
API, no order placement from strategy code, no machine learning, no strategy router
(Phase 14), no trend-continuation or mean-reversion strategies (Phases 13/15). The
risk engine remains the final authority; mainnet remains disabled.
