# Validation Gates (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned** — partially enforced today.

**Enforced now (Phase 1):** mainnet hard gates, instance-isolation requirements,
order-ownership prefix checks, dashboard-auth requirements, and the deterministic
pre-trade entry gates — all covered by `tests/`. See [`safety.md`](safety.md).

**Planned:** promotion gates between modes (backtest → paper → shadow → demo →
mainnet), champion/challenger acceptance criteria, and data-quality gates for
market data. These arrive with the relevant later phases.
