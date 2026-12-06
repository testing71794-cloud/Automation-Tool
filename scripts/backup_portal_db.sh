#!/usr/bin/env bash
# Timestamped copy of portal.db → data/backups/
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$REPO_ROOT/data/config/.env"
DB_REL="data/portal.db"
if [[ -f "$ENV_FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    if [[ "$line" =~ ^[[:space:]]*PORTAL_DB_PATH[[:space:]]*=[[:space:]]*(.+)$ ]]; then
      DB_REL="${BASH_REMATCH[1]//\"/}"; DB_REL="${DB_REL//\'/}"
    elif [[ "$line" =~ ^[[:space:]]*DATABASE_URL[[:space:]]*=[[:space:]]*sqlite:///(.+)$ ]]; then
      DB_REL="${BASH_REMATCH[1]//\"/}"; DB_REL="${DB_REL//\'/}"
    fi
  done < "$ENV_FILE"
fi
if [[ "$DB_REL" = /* ]]; then DB_PATH="$DB_REL"; else DB_PATH="$REPO_ROOT/$DB_REL"; fi
BACKUPS="$REPO_ROOT/data/backups"
[[ -f "$DB_PATH" ]] || { echo "Database not found: $DB_PATH" >&2; exit 1; }
mkdir -p "$BACKUPS"
STAMP="$(date +%Y%m%d_%H%M%S)"
DEST="$BACKUPS/portal_${STAMP}.db"
cp "$DB_PATH" "$DEST"
echo "Backed up to $DEST"