#!/usr/bin/env bash
# Restore the Opus PostgreSQL database from a gzipped pg_dump.
#   ./scripts/restore_db.sh backups/crypto_bot_opus_2026-06-14.sql.gz
#
# WARNING: this overwrites existing data. Stop the dashboard first:
#   docker compose --env-file .env.opus stop dashboard
set -euo pipefail

ENV_FILE="${ENV_FILE:-.env.opus}"
DB_NAME="crypto_bot_opus"
DB_USER="crypto_bot_opus"
BACKUP_FILE="${1:?usage: restore_db.sh <backup.sql.gz>}"

[ -f "$BACKUP_FILE" ] || { echo "No such file: $BACKUP_FILE" >&2; exit 1; }

echo "Restoring $DB_NAME from $BACKUP_FILE (existing data will be overwritten)"
gunzip -c "$BACKUP_FILE" | docker compose --env-file "$ENV_FILE" exec -T postgres \
  psql -U "$DB_USER" -d "$DB_NAME"
echo "Restore complete. Re-run migrations if needed: docker compose --env-file $ENV_FILE run --rm migrate"
