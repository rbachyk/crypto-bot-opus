#!/usr/bin/env bash
# Back up the Opus PostgreSQL database from the running compose stack.
#   ./scripts/backup_db.sh                 # writes backups/crypto_bot_opus_<date>.sql.gz
set -euo pipefail

ENV_FILE="${ENV_FILE:-.env.opus}"
DB_NAME="crypto_bot_opus"
DB_USER="crypto_bot_opus"
OUT_DIR="${OUT_DIR:-backups}"
mkdir -p "$OUT_DIR"
OUT_FILE="$OUT_DIR/${DB_NAME}_$(date +%F_%H%M%S).sql.gz"

echo "Backing up $DB_NAME -> $OUT_FILE"
docker compose --env-file "$ENV_FILE" exec -T postgres \
  pg_dump -U "$DB_USER" -d "$DB_NAME" | gzip > "$OUT_FILE"
echo "Done: $OUT_FILE"
