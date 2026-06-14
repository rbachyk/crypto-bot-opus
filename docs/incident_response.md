# Incident Response (Opus) — Phase 9

> **Claude Opus implementation.** Operational runbook for the VPS deployment. This
> covers **demo/paper/shadow** operations — **mainnet stays disabled** (Phase 18+).

## Severity & first action

| Situation | First action |
| --- | --- |
| Suspected runaway / wrong behaviour | **Emergency stop** (below). Prefer stopping over investigating live. |
| Risk anomaly (drawdown, loss limit) | Pause new entries; review `/status`, `/performance/summary`, `/audit`. |
| Data/exchange errors | Check logs; the risk engine blocks on stale data / disconnects. |
| Host/service down | Containers auto-restart (`unless-stopped`); verify, then triage. |
| Suspected credential leak | Rotate the affected Bybit **demo** key (revoke + re-issue); update `.env.opus`; redeploy. |

## Emergency stop & flatten

**Emergency stop blocks new entries** (risk engine + dashboard control):

```bash
# Authenticated dashboard control (preferred):
curl -s -u admin:PASS -X POST http://127.0.0.1:8503/bot/emergency-stop
curl -s -u admin:PASS -X POST http://127.0.0.1:8503/bot/pause            # pause entries only
```

`emergency-stop` sets the persisted flag (`bot_control_state`, instance `opus`) and
audits it; the trading/execution path refuses new orders while active. Clearing it
requires authentication: `POST /bot/clear-emergency-stop`.

**Flatten** (demo execution, Phase 8) cancels only `CBOT_OPUS`-owned open orders and
closes Opus exposure; it **never** touches foreign-prefix (`CBOT_CODEX`/
`CBOT_CLAUDE`) orders. Note Bybit positions are account-level per symbol — see
[`bybit_demo_setup.md`](bybit_demo_setup.md).

**Hard stop** (take the surface down entirely):

```bash
docker compose --env-file .env.opus stop dashboard   # stop serving; DB + data preserved
```

## Diagnose

```bash
docker compose --env-file .env.opus ps                       # health
docker compose --env-file .env.opus logs --since=30m | grep -iE 'error|critical'
curl -s -u admin:PASS http://127.0.0.1:8503/status           # bot/risk/emergency state
curl -s -u admin:PASS http://127.0.0.1:8503/audit            # recent audit events
curl -s -u admin:PASS 'http://127.0.0.1:8503/logs/recent'    # recent activity
```

Every record/log carries `bot_instance_id=opus`, environment, and trading mode.
Secrets are never logged.

## Recover

```bash
docker compose --env-file .env.opus up -d            # restart stopped services
docker compose --env-file .env.opus run --rm migrate # re-apply migrations if needed
# DB corruption: restore the latest backup (see deployment_vps.md)
docker compose --env-file .env.opus stop dashboard
./scripts/restore_db.sh backups/crypto_bot_opus_<ts>.sql.gz
docker compose --env-file .env.opus start dashboard
```

The system recovers cleanly from a restart: PostgreSQL data persists in the `pgdata`
volume, and the dashboard reloads control state from the database.

## Post-incident

- Confirm `/status` shows the expected `bot_status`, `emergency_stop_active`, and
  risk state.
- Verify mainnet remains disabled: `/config` → `mainnet_trading_allowed: false`.
- Record what happened, the trigger, and the fix in an incident note.
- If a control flag was set during the incident, decide deliberately before clearing
  it (clearing requires auth).

## Do not

- Do **not** enable mainnet to "fix" an incident.
- Do **not** publish raw Docker ports to debug.
- Do **not** disable dashboard auth or add unauthenticated controls.
- Do **not** cancel/flatten foreign-prefix orders.
