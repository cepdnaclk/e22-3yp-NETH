#!/bin/sh
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
INTERVAL_SEC="${BACKUP_INTERVAL_SEC:-86400}"

mkdir -p "$BACKUP_DIR"

run_backup() {
  STAMP=$(date -u +%Y%m%dT%H%M%SZ)
  TARGET="$BACKUP_DIR/neth_${STAMP}.dump"
  pg_dump -h "${PGHOST:-postgres}" -U "${PGUSER:-neth}" -d "${PGDATABASE:-neth}" -Fc -f "$TARGET"
  test -s "$TARGET"
  sha256sum "$TARGET" > "${TARGET}.sha256"
  find "$BACKUP_DIR" -name "neth_*.dump*" -mtime "+${RETENTION_DAYS}" -delete
  echo "Verified PostgreSQL backup: $TARGET"
}

if [ "${1:-}" = "--once" ]; then
  run_backup
  exit 0
fi

while true; do
  run_backup || echo "Backup failed at $(date -u)" >&2
  sleep "$INTERVAL_SEC"
done
