# VPS Deployment: Caddy + Cloudflare (Opus)

> **Claude Opus implementation.** Status: **dashboard/API implemented (Phase 7);
> Docker Compose deployment implemented (Phase 9).** Caddy terminates TLS and
> reverse-proxies the public hostname to the localhost-only dashboard port.

## Cloudflare DNS

- In Cloudflare, add a DNS record for **`crypto-bot-opus.datonum.com`**:
  - **Type `A`** → your VPS public IPv4 (or `AAAA` for IPv6).
  - **Proxy status:** Proxied (orange cloud) is recommended for edge TLS/DDoS
    protection; DNS-only (grey cloud) also works if you prefer Caddy-only TLS.
  - **SSL/TLS mode** (if proxied): **Full (strict)** — Caddy serves a valid cert.
- The Codex/Claude implementations use their **own** hostnames (e.g.
  `crypto-bot-codex.…`, `crypto-bot-claude.…`) — never share a hostname.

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

The single dashboard service serves both the API and the HTML dashboard on
`127.0.0.1:8503`, so one reverse-proxy target suffices:

```caddyfile
crypto-bot-opus.datonum.com {
    encode zstd gzip

    # Layer 1: Caddy Basic Auth (edge gate, before the app is reached).
    # Credentials come from the environment — never hardcode a hash in the repo.
    basic_auth {
        {$CADDY_BASIC_AUTH_USERNAME} {$CADDY_BASIC_AUTH_HASH}
    }

    # Reverse proxy to the localhost-bound dashboard (API + UI are one app).
    reverse_proxy 127.0.0.1:8503
}
```

Provide the credentials via Caddy's environment (e.g. in the systemd unit or a
Caddy env file — never committed):

```bash
CADDY_BASIC_AUTH_USERNAME=opusadmin
CADDY_BASIC_AUTH_HASH='$2a$14$…'   # bcrypt hash from `caddy hash-password`
```

> If you later run a **separate** API service on `127.0.0.1:8003`, add a matching
> route, e.g. `handle_path /api/* { reverse_proxy 127.0.0.1:8003 }`. Today the
> dashboard app already serves the API, so this is not needed.

Generate the Basic Auth hash:

```bash
caddy hash-password            # prompts for the password, prints a bcrypt hash
# or
caddy hash-password --plaintext 'your-strong-password'
```

The same bcrypt hash can also be used by the **app-level** auth
(`DASHBOARD_AUTH_PASSWORD_HASH`).

## Reload Caddy safely

```bash
caddy validate --config /etc/caddy/Caddyfile     # check before applying
sudo systemctl reload caddy                       # zero-downtime reload (preferred)
# or, if running caddy directly:
caddy reload --config /etc/caddy/Caddyfile
sudo systemctl status caddy                       # confirm it's running
```

`reload` applies config without dropping connections. Avoid `restart` unless
`reload` fails.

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

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `502 Bad Gateway` from Caddy | Is the dashboard up + healthy? `docker compose --env-file .env.opus ps`; `curl -fsS http://127.0.0.1:8503/health` on the VPS. |
| TLS cert errors | DNS resolves to the VPS; ports `80`/`443` open to the internet; `journalctl -u caddy` for ACME errors; Cloudflare SSL mode = Full (strict). |
| Repeated Basic Auth prompt | `CADDY_BASIC_AUTH_HASH` is a valid bcrypt hash for the username; re-generate with `caddy hash-password`. |
| App returns `401` after Caddy auth | Expected — app-level auth (`DASHBOARD_AUTH_*`) is a second layer; provide app credentials too. |
| Port reachable publicly | `ss -tlnp | grep -E '8503|8003'` must show `127.0.0.1` only; fix the compose `ports` mapping; check the firewall. |
| Cloudflare 521/522 | Origin unreachable — VPS firewall/Caddy down, or the orange-cloud origin IP/port is wrong. |
| Changes not applied | `caddy validate` then `systemctl reload caddy`; confirm you edited the live Caddyfile. |

Never debug by publishing raw Docker ports to `0.0.0.0`. Keep `127.0.0.1`-only and
go through Caddy.
