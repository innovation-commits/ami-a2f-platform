#!/usr/bin/env bash
# Drop and recreate a local dev/test database, then migrate. DEV ONLY.
set -euo pipefail
DB=${1:-a2f}
su postgres -c "dropdb --if-exists $DB" && su postgres -c "createdb -O a2f_owner $DB"
alembic -x url=postgresql+psycopg://a2f_owner:devowner@127.0.0.1:5432/$DB upgrade head
