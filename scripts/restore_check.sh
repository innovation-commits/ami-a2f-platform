#!/usr/bin/env bash
# Restore a backup into a scratch database and compare row counts with the source. DEV/OPS check; never targets production.
# Usage: scripts/restore_check.sh backups/a2f_....dump
set -euo pipefail
DUMP=$1; SCRATCH=a2f_restore_check
su postgres -c "dropdb --if-exists $SCRATCH" && su postgres -c "createdb -O a2f_owner $SCRATCH"
pg_restore --no-owner --dbname="postgresql://a2f_owner:devowner@127.0.0.1:5432/$SCRATCH" "$DUMP"
for t in institution finance_product eligibility_rule document_requirement import_ledger audit_log evidence; do
  a=$(psql -At "postgresql://a2f_owner:devowner@127.0.0.1:5432/a2f" -c "select count(*) from $t")
  b=$(psql -At "postgresql://a2f_owner:devowner@127.0.0.1:5432/$SCRATCH" -c "select count(*) from $t")
  printf "%-22s source=%-6s restored=%-6s %s\n" "$t" "$a" "$b" "$([ "$a" = "$b" ] && echo OK || echo MISMATCH)"
done
