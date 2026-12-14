# AMI A2F Intelligence & Matching Platform

A web application for AMI's Access to Finance work. It holds one governed catalogue of finance institutions, products and time-bound calls across countries; watches approved public sources for new and changed opportunities; routes every finding through human review before publication; and matches consented SME profiles to products with rule-by-rule explanations.

Built to the controlling spec `AMI_A2F_Interactive_Platform_PRD_v2.docx` and the v2 build brief. Spreadsheets are migration inputs and exports only.

**Current state:** a tested vertical slice that runs locally. Not deployed to any server. The live crawler has only been run against a local fictional fixture site, because this build environment cannot reach funder websites. See [docs/status_and_backlog.md](docs/status_and_backlog.md) for the full status table.

## What is in the box

| Area | Where |
|---|---|
| Web app (FastAPI + server-rendered pages + htmx) | `a2f/web/` |
| JSON API v1 + OpenAPI (`/api/docs`) | `a2f/api/v1.py`, `docs/openapi.json` |
| Database schema, constraints, row-level security | `sql/0001_core.sql` … `0003`, run through Alembic (`migrations/`) |
| Matching engine (pure functions) | `a2f/matching/engine.py`, spec in `docs/matching_spec.md` |
| Discovery: fetcher, connectors, change detection | `a2f/discovery/` |
| Durable job queue, scheduler, worker | `a2f/jobs/` |
| Review workflow, freshness sweeps, notifications | `a2f/governance/` |
| Workbook importers + curated crosswalk | `a2f/importers/` |
| Taxonomies, countries, SME attribute dictionary, decision register | `a2f/reference/*.yaml` |
| Tests (71 pytest + 20-check browser walkthrough) | `tests/`, `scripts/ui_walkthrough.js` |
| Handover documents | `docs/` |

## Run it locally

Needs Python 3.12+ and PostgreSQL 16.

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

Create the two database roles and the database (once). Use your own passwords:

```bash
sudo -u postgres psql -c "CREATE ROLE a2f_owner LOGIN PASSWORD 'change-me-owner';" -c "CREATE ROLE a2f_app LOGIN PASSWORD 'change-me-app';" -c "CREATE DATABASE a2f OWNER a2f_owner;"
```

Copy `.env.example` to `.env` and set `A2F_DATABASE_URL`, `A2F_DATABASE_OWNER_URL`, `A2F_SECRET_KEY` and (for a demo) `A2F_DEMO_PASSWORD`. Then:

```bash
alembic upgrade head
```

```bash
python -m a2f.cli seed-reference && python -m a2f.cli seed-decisions
```

```bash
python -m a2f.cli create-user --email you@example.org --name "Your Name" --role admin --password "a-long-password"
```

Import the legacy workbooks (read-only, idempotent; re-running the same file does nothing):

```bash
python -m a2f.cli import "data/legacy/A2F Version 0 - Finance Provider+ Products Table Concept.xlsx" data/legacy/Kenya_SME_Funder_Directory_2026.xlsm
```

Start the web app and, in a second terminal, the background worker:

```bash
uvicorn a2f.web.app:app --host 127.0.0.1 --port 8000
```

```bash
python -m a2f.cli worker
```

Open http://127.0.0.1:8000.

### Demo database in one step (dev machines only)

`scripts/bootstrap_demo.sh` drops and rebuilds the local `a2f` database, loads reference data, creates one demo user per role (`<role>@demo.a2f.local`, password from `A2F_DEMO_PASSWORD`), imports both workbooks and adds a small catalogue of **fictional** records named "DEMO …" so every match outcome can be shown. Demo records never appear in exports, the API feed or external views. The script refuses to create demo users when `A2F_ENV=production`.

## Tests

```bash
python -m pytest
```

Uses a separate `a2f_test` database (reset at the start of the run). Covers matching UAT cases, discovery over real HTTP against fixture pages, idempotency, permissions, row-level security, four-eyes rules, migration reconciliation and web endpoints.

Browser walkthrough with screenshots (needs the app on :8000 and the fixture site on :8765, see the script header):

```bash
node scripts/ui_walkthrough.js
```

## Deploy

`Dockerfile` and `docker-compose.yml` describe a single-host deployment (Postgres, one-off migrate job, web, worker). **They were written but not built or run in this environment** (no Docker daemon was available). Steps for a real deployment, including TLS, secrets, backups and keeping the scheduler alive, are in [docs/operations_runbook.md](docs/operations_runbook.md).

## Configure sources and keep monitoring running

1. An analyst adds a source under **Sources** (URL, connector type, parser configuration, cadence). It starts inactive.
2. An admin reviews the site's terms and robots.txt, records what they checked, and approves it. Only approved sources are ever fetched.
3. The worker (`python -m a2f.cli worker`) must run continuously. Each tick it schedules one check per source per cadence slot and an hourly sweep for deadlines, stale records, review SLAs and silent sources. Jobs survive restarts.
4. Watch **Dashboard → Source health** and **Notifications**. Failing, blocked and parser-drift sources raise notifications; three consecutive failures put a review task in the discovery inbox. An unreachable page never closes an opportunity by itself.

Details and parser configuration examples: [docs/operations_runbook.md](docs/operations_runbook.md).

## Key documents

- [Source audit and field crosswalk](docs/source_audit_and_crosswalk.md)
- [Matching rule specification](docs/matching_spec.md)
- [API contract and sample payload](docs/api_contract.md)
- [Deploying on Vercel](docs/deploy_vercel.md)
- [Operations runbook (SOP, RACI, deployment, backups)](docs/operations_runbook.md)
- [User guide](docs/user_guide.md)
- [Security and privacy notes](docs/security_privacy.md)
- [Status table, P0/P1/P2 backlog, assumptions, research backlog](docs/status_and_backlog.md)
- Migration ledger: `docs/migration_ledger.csv` (every source row with disposition and original values), counts in `docs/migration_reconciliation_counts.txt`
- Screenshots: `docs/screenshots/`
