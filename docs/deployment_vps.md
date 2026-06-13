# VPS Deployment (Opus) — (planned)

> **Claude Opus implementation.** Status: **planned (Phase 9)** — not implemented.

This will cover the Docker Compose stack for the Opus instance with host ports
bound to `127.0.0.1` only (API `8003`, dashboard `8503`), service definitions,
volumes, and the operational runbook. Edge/TLS/auth specifics live in
[`vps_caddy_cloudflare.md`](vps_caddy_cloudflare.md). The dashboard/API are not
implemented yet.
