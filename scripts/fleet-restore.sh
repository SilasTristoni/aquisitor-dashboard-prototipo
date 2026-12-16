#!/bin/sh
set -eu
archive=${1:?Informe o dump e mantenha o arquivo .sha256 ao lado}
sha256sum -c "$archive.sha256"
name="restore_$(date -u +%Y%m%d%H%M%S)"
db() { docker compose -f docker-compose.fleet.yml exec -T database "$@"; }
db createdb -U postgres -O fleet "$name"
db pg_restore -U postgres --single-transaction --exit-on-error --no-owner --role=fleet -d "$name" < "$archive"
db psql -U postgres -d "$name" -v ON_ERROR_STOP=1 -c 'SELECT version_num FROM fleet_version; SELECT count(*) FROM fleet_receipts; SELECT count(*) FROM measurement_sessions;'
printf 'Cópia restaurada para conferência em %s\n' "$name"
