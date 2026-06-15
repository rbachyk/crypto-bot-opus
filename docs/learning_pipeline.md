# Learning Pipeline (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned (Phase 10+)** — not implemented.

This will define **controlled, offline** learning via champion/challenger
validation. Rules already fixed: no unrestricted online learning; the live
model/config must not self-modify during trading; ML may only **propose/filter**
trades while the deterministic risk engine retains final authority. No ML exists
yet.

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
`last_validation_report_id` link, persisted router/validation decisions, and the ML
trade-quality filter itself (Phase 16). The three current candidates
(`VolatilityExpansionBreakoutStrategy`, `RegimeTrendContinuationStrategy`, and the
`RangeMeanReversionVWAPStrategy` countertrend challenger) are registered as
`backtest_only` challengers with promotion blocked pending Gate A.
