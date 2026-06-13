# Incident Response (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned** — not implemented.

This will define detection, the emergency-stop / flatten procedures, escalation,
and post-incident review for the Opus instance. The `emergency_stop_active` gate
(`safety.gates`) already blocks new entries deterministically; the flatten/execution
path is a later phase.
