#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname thermopower <<'SQL'
\getenv secret FLEET_DB_PASSWORD
CREATE ROLE fleet LOGIN PASSWORD :'secret';
ALTER DATABASE thermopower OWNER TO fleet;
ALTER SCHEMA public OWNER TO fleet;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
