#!/usr/bin/env bash
# Build a local demo database from scratch: schema, reference data, demo users, legacy imports, DEMO catalogue.
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/reset_dev_db.sh "${1:-a2f}"
python -W ignore -m a2f.cli seed-reference
python -W ignore -m a2f.cli seed-decisions
python -W ignore -m a2f.cli seed-demo-users
python -W ignore -m a2f.cli import "data/legacy/A2F Version 0 - Finance Provider+ Products Table Concept.xlsx" data/legacy/Kenya_SME_Funder_Directory_2026.xlsm > /dev/null
python -W ignore -m a2f.cli enrich
python -W ignore -m a2f.cli seed-demo-catalogue
python -W ignore -m a2f.cli sweeps
python -W ignore -m a2f.cli reconciliation
