#!/bin/sh
set -eu
umask 077
dir=${1:?Informe um volume externo protegido}
test -d "$dir"
archive="$dir/thermopower-$(date -u +%Y%m%dT%H%M%SZ).dump"
test ! -e "$archive"
docker compose -f docker-compose.fleet.yml exec -T database pg_dump -U postgres -Fc thermopower > "$archive.part"
docker compose -f docker-compose.fleet.yml exec -T database pg_restore --list < "$archive.part" >/dev/null
mv "$archive.part" "$archive"
sha256sum "$archive" > "$archive.sha256"
printf '%s\n' "$archive"
