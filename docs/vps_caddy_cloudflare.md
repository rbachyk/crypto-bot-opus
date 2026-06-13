# VPS Deployment: Caddy + Cloudflare (Opus)

> **Claude Opus implementation.** The dashboard/API are **(planned)** — this
> document specifies how they will be exposed. Nothing here is wired up yet.

## Domain & ports

- Public URL: **`https://crypto-bot-opus.datonum.com`** (Opus only).
- The user configures **Cloudflare DNS** to point the hostname at the VPS.
- Opus local ports: **API `8003`**, **dashboard `8503`**.
- The Codex and Claude implementations use their **own** hostnames and ports.

## Golden rules

- **Raw dashboard/API ports must NOT be exposed publicly.**
- Docker Compose **must bind host ports to `127.0.0.1` only**.
- **Caddy reverse-proxies to localhost-only ports** and terminates TLS.
- Use **both** Caddy Basic Auth **and** app-level auth (defence in depth — see
  below).
- No hardcoded dashboard credentials; secrets come from env / excluded files.

## Docker Compose port binding

Correct (localhost-only — Caddy is the only thing that can reach it):

```yaml
ports:
  - "127.0.0.1:8503:8503"   # dashboard
  - "127.0.0.1:8003:8003"   # API
```

Avoid (publishes the raw port to every interface):

```yaml
ports:
  - "8503:8503"   # ❌ publicly exposed — do not do this
```

## Caddyfile (Opus)

```caddyfile
crypto-bot-opus.datonum.com {
    encode zstd gzip

    # Layer 1: Caddy Basic Auth (edge gate, before the app is reached).
    basic_auth {
        # Generate with: caddy hash-password
        opusadmin JDJhJDE0J... # bcrypt hash — never commit a real one
    }

    # Reverse proxy to the localhost-bound dashboard (and /api to the API port).
    handle_path /api/* {
        reverse_proxy 127.0.0.1:8003
    }
    reverse_proxy 127.0.0.1:8503
}
```

Generate the Basic Auth hash:

```bash
caddy hash-password            # prompts for the password, prints a bcrypt hash
# or
caddy hash-password --plaintext 'your-strong-password'
```

## Why both Caddy Basic Auth and app-level auth?

- **Caddy Basic Auth** is an edge gate: it blocks unauthenticated requests before
  they ever reach the application, shrinking the attack surface and keeping
  scanners/bots out.
- **App-level auth** (`DASHBOARD_AUTH_*`) protects the dashboard and **control
  routes** with session/CSRF semantics the proxy can't provide, and remains in
  force even if the proxy is misconfigured or bypassed (e.g. someone reaches a
  localhost port directly on the host).
- Together they provide defence in depth: a single misconfiguration on either
  layer does not expose control of the bot.

The application enforces auth in code too: for demo/mainnet environments and any
order-placing mode, `Settings` **requires** `DASHBOARD_AUTH_ENABLED=true` plus a
password or password hash, or it refuses to start.

## Firewall notes

- Allow inbound only `80`/`443` (Caddy). Block direct inbound to `8003`/`8503`.
- Example UFW:

  ```bash
  ufw default deny incoming
  ufw allow 22/tcp        # SSH (restrict source if possible)
  ufw allow 80,443/tcp    # Caddy / TLS
  ufw enable
  ```

- Because Docker binds to `127.0.0.1`, the app ports are not reachable from off-box
  even if a firewall rule is missed — but keep both protections.
- Use Cloudflare proxy (orange cloud) for TLS/edge protection; keep the origin
  reachable only via Caddy.

## Pre-exposure checklist

- [ ] Cloudflare DNS record → VPS, proxied.
- [ ] Host ports bound to `127.0.0.1` only (verify with `ss -tlnp`).
- [ ] Caddy Basic Auth hash set via `caddy hash-password` (not committed).
- [ ] App-level `DASHBOARD_AUTH_*` configured (password or hash, not committed).
- [ ] Firewall denies direct `8003`/`8503` from outside.
- [ ] No secrets in the repo or image layers.
