#!/usr/bin/env bash
# Logical backup of the A2F database (owner role). Keep backups encrypted and off the database host.
# Usage: scripts/backup.sh [output_dir]     Requires A2F_DATABASE_OWNER_URL (postgresql+psycopg://...) or PG* env vars.
set -euo pipefail
OUT=${1:-backups}; mkdir -p "$OUT"
URL=${A2F_DATABASE_OWNER_URL:-postgresql://a2f_owner:devowner@127.0.0.1:5432/a2f}
URL=${URL/postgresql+psycopg:/postgresql:}
F="$OUT/a2f_$(date -u +%Y%m%dT%H%M%SZ).dump"
pg_dump --format=custom --no-owner --dbname="$URL" --file="$F"
sha256sum "$F" > "$F.sha256"
echo "$F"
