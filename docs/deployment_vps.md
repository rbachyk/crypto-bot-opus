# VPS Deployment (Opus) — Phase 9

> **Claude Opus implementation.** Status: **implemented (Phase 9).** Docker Compose
> stack with persistent PostgreSQL, the authenticated dashboard/API bound to
> **localhost only**, healthchecks, restart policies, and backup/restore. **Mainnet
> stays disabled** — this stack does not bypass any hard gate.

## What runs

| Service | Image / build | Host port | Purpose |
| --- | --- | --- | --- |
| `postgres` | `postgres:16-alpine` | **none** (internal only) | persistent DB (`pgdata` volume) |
| `migrate` | `Dockerfile` | — | one-shot `alembic upgrade head`, then exits |
| `dashboard` | `Dockerfile` | **`127.0.0.1:8503`** | FastAPI dashboard **+ read API** (one app) |
| `tools` | `Dockerfile` | **none** (profile `tools`) | on-demand script runner (e.g. Gate A); not started by `up` |

The `tools` service lets research/ops scripts run **in Docker** against the internal
Postgres (no local Postgres, no published DB port). It mounts the host `./data` (CSVs)
read-only. Invoke via `make gate-a ARGS="…"` / `make tools ARGS="…"` or
`docker compose --profile tools run --rm tools python scripts/<name>.py …`.

The dashboard service serves both the API and the HTML dashboard. `API_PORT` (8003)
is reserved for a **(planned)** separate API service; when added it must also bind
`127.0.0.1` only. There is no long-running trading worker yet — paper/shadow/demo
runs are one-off commands (see other docs).

> **Localhost-only by design:** inside the container the app binds `0.0.0.0:8503`,
> but the compose `ports` mapping binds it to `127.0.0.1` on the host. Caddy
> reverse-proxies the public hostname → `127.0.0.1:8503`. **Never** change the
> mapping to a bare `8503:8503` (that publishes to all interfaces).

## Required environment

Copy the template and edit (`.env.opus` is git-ignored; the example has placeholders
only):

```bash
cp .env.opus.example .env.opus
```

Set at minimum: `POSTGRES_PASSWORD`, `DASHBOARD_AUTH_USERNAME` +
(`DASHBOARD_AUTH_PASSWORD_HASH` *preferred*, or `DASHBOARD_AUTH_PASSWORD`), and —
for demo execution — `BYBIT_DEMO_API_KEY` / `BYBIT_DEMO_API_SECRET` (keys **must not**
have withdrawal permission). Keep `ENABLE_MAINNET_TRADING=false` and
`DASHBOARD_AUTH_ENABLED=true`. Compose builds the app's `DATABASE_URL` from
`POSTGRES_PASSWORD` (pointing at the `postgres` service), so you don't set it
separately.

## Build, migrate, start

```bash
docker compose --env-file .env.opus up -d --build   # migrate runs first, then dashboard
docker compose --env-file .env.opus ps              # status + health
```

Migrations run automatically (the `migrate` service). To run them explicitly:

```bash
docker compose --env-file .env.opus run --rm migrate
```

(Convenience `make` targets exist: `make up`, `make ps`, `make logs`, `make migrate`,
`make backup`, `make restore FILE=...`, `make health` — all wrap
`docker compose --env-file .env.opus`.)

## Health

```bash
curl -fsS http://127.0.0.1:8503/health      # {"status":"ok","bot_instance_id":"opus"}
docker compose --env-file .env.opus ps      # dashboard should be "healthy"
```

`/health` is the only unauthenticated route. Healthchecks expose no secrets and do
not require mainnet.

## Logs

```bash
docker compose --env-file .env.opus logs -f                 # all services
docker compose --env-file .env.opus logs -f dashboard       # dashboard/API
docker compose --env-file .env.opus logs -f postgres        # database
docker compose --env-file .env.opus logs --since=1h dashboard | grep -i error
```

App logs are structured (JSON when `LOG_JSON=true`) and carry `bot_instance_id`
(`opus`), level, and timestamp; service name comes from the compose service. Secrets
are never logged.

## Safe restart / stop

```bash
docker compose --env-file .env.opus restart dashboard   # restart one service
docker compose --env-file .env.opus stop                # stop (keeps containers + volume)
docker compose --env-file .env.opus down                # remove containers (KEEPS pgdata)
# docker compose --env-file .env.opus down -v           # DANGER: also deletes the DB volume
```

`postgres` and `dashboard` use `restart: unless-stopped` (auto-recover after crash/
reboot); `migrate` uses `restart: no` (one-shot).

## Backup & restore

```bash
./scripts/backup_db.sh                                   # -> backups/crypto_bot_opus_<ts>.sql.gz
# restore (overwrites data — stop the dashboard first):
docker compose --env-file .env.opus stop dashboard
./scripts/restore_db.sh backups/crypto_bot_opus_<ts>.sql.gz
docker compose --env-file .env.opus start dashboard
```

Equivalent raw commands (service/user/db = `postgres` / `crypto_bot_opus` /
`crypto_bot_opus`):

```bash
docker compose --env-file .env.opus exec -T postgres \
  pg_dump -U crypto_bot_opus crypto_bot_opus | gzip > backups/crypto_bot_opus_$(date +%F).sql.gz
```

`backups/` is git-ignored. Store backups off-box.

## Verify deployment safety

```bash
# 1) Ports are localhost-only (no 0.0.0.0 / public bind):
docker compose --env-file .env.opus ps --format '{{.Name}} {{.Ports}}'   # expect 127.0.0.1:8503
ss -tlnp | grep 8503                                                     # expect 127.0.0.1:8503

# 2) Dashboard auth is enforced (control routes reject unauthenticated):
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8503/status            # 401
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8503/bot/pause # 401
curl -s -u admin:PASS http://127.0.0.1:8503/status | head -c 80                  # 200

# 3) Secrets are not exposed and mainnet is disabled:
curl -s -u admin:PASS http://127.0.0.1:8503/config | python -m json.tool         # no keys; mainnet_trading_allowed=false
```

The automated check `tests/deploy/` asserts the compose binds ports to `127.0.0.1`
only, PostgreSQL is unpublished, healthchecks/volume/restart exist, and the env
templates contain placeholders only.

## TLS / public access

Public access is via **Caddy** (TLS + Basic Auth) reverse-proxying
`crypto-bot-opus.datonum.com` → `127.0.0.1:8503`. See
[`vps_caddy_cloudflare.md`](vps_caddy_cloudflare.md). Do **not** publish raw Docker
ports; only `80`/`443` (Caddy) should be open to the internet.

## Planned

Separate API service on `8003`; a long-running demo/trading worker service; image
publishing to a registry; and automated off-box backup rotation.
