# Strategy Contract (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned (Phase 4)** — not implemented.

This will define the strategy interface: strategies emit **proposals** (entry,
stop, target, side, rationale) and never place orders directly. Every proposal
passes through centralized portfolio risk before any order placement, and the
deterministic risk engine has final authority. The `RejectReason` catalogue in
`domain.enums` is the shared rejection vocabulary. No strategies exist yet beyond
domain placeholders.
