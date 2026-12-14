# Status, backlog, assumptions and research plan

Build date: 17 November 2026. Environment: cloud build container with PostgreSQL 16, Python 3.13 and headless Chromium. The container has no Docker daemon and its network policy blocks funder websites.

## 1. Candid status table

| Capability | Status | Evidence |
|---|---|---|
| Login, sessions, six roles, server-side permissions | **Working, tested** | `test_web_rbac.py`, walkthrough |
| Persistent Postgres schema, migrations (3), constraints, row-level security | **Working, tested** | Alembic upgrade run on dev DB; security tests |
| Persists across restart | **Working, tested** | Web server restarted; match run MRN-000001 and SME profile still readable afterwards |
| Workbook migration with row lineage, reconciliation, failed-row report | **Working, tested** | 256 ledger rows, 0 failed; `docs/migration_ledger.csv` |
| Opportunity explorer: search, filters, sort, shortlist, compare, saved views | **Working, tested** (saved views are per browser session) | walkthrough |
| Product / institution / call detail with evidence, lineage, versions | **Working, tested** | walkthrough |
| SME matching: hard gates, unknowns, availability, documents, ranking, explanations, run versioning, stale flags, overrides | **Working, tested** | 25 engine cases, DB test, walkthrough |
| Discovery inbox: triage → verify → approve, four-eyes, audit | **Working, tested** | discovery + workflow tests, walkthrough |
| Connectors: HTML listing, HTML page, RSS, JSON API | **Working, tested** (HTML listing and RSS over local HTTP fixtures; HTML page and JSON API by parser tests) | `test_discovery.py`, `test_connectors.py` |
| Change detection with before/after diff; idempotent re-runs | **Working, tested** | deadline-change test, walkthrough |
| robots.txt, per-domain rate limit, retry/backoff, parser drift, dead-link handling | **Working, tested** | `test_discovery.py`, `test_connectors.py` |
| Job queue + scheduler + worker | **Working, tested locally** | scheduler/worker tests; `worker --once` in walkthrough |
| **Live crawling of real funder sites** | **Not run.** The build environment's network policy blocks funder domains. No live results exist and none are claimed | — |
| **Continuously running hosted scheduler** | **Not running.** Nothing is deployed | — |
| Dashboard: deadlines, discoveries, coverage, source health, stale counts | **Working** | walkthrough screenshots |
| Notifications: in-app inbox | **Working** | sweeps + discovery tests |
| Notifications: email / Slack | **Unconfigured** (settings exist, no delivery code wired) | — |
| Programme / country views as saved filters | **Working** | walkthrough |
| Approved-records export (JSON/CSV) and feed API | **Working, tested**; currently returns 0 records because nothing real is verified yet | `test_reviewer_then_publisher_flow` |
| Admin: users, roles, API keys, taxonomies, countries, dictionary, audit, imports, decisions | **Working** | smoke test |
| Record editor (PRD FR-02): create/edit funders, products, calls, rules, documents; material edits force re-verification | **Working, tested** | `test_editor.py` |
| Mark funder inactive (excluded from matching, feed and default search; kept for history) | **Working, tested** | `test_editor.py` |
| Change log page + spreadsheet/CSV download (one rolling file) | **Working, tested** | `test_editor.py` |
| Automatic copy of the change log to a Google Sheet | **Unconfigured**: needs a Google service account from AMI IT | — |
| Uganda FSP import (.xls) | **Working, tested**: 20 providers, 26 products | `test_import_uganda.py` |
| SME profile from diagnostic report | **Not started**: waiting for a sample report | — |
| Backups: pg_dump script + restore check | **Working, tested once** | restore check matched all key tables |
| Docker / compose deployment | **Written, not built or run** | no Docker daemon available |
| SSO, MFA, password reset, login rate limiting | **Future work** | — |
| Automated SME profile deletion at retention date | **Future work (P1)** | — |
| Mobile layout | **Working** (no horizontal overflow at iPhone 13 width) | walkthrough |
| Kenya funder research (own research, per PRD and your instruction) | **Not started.** Awaiting your go-ahead on scope and network access | — |

## 2. Backlog

### P0: before an operational pilot (R2)
1. **Kenya research pass** (section 4). Verify and publish the first real records.
2. **Network access for official funder domains.** Allow each domain explicitly and keep a list. Then run the connectors live and tune parsers.
3. **Deployment.** Choose a host, build and run the containers, set up TLS, secrets and managed Postgres backups, and add an uptime alert on `/healthz`.
4. **Name the people.** Assign named reviewers and publishers per country; record them in the RACI.
5. **Matching policy sign-off.** Approve the hard-rule threshold, outcome wording and score weights (decision register).
6. **Privacy review.** Legal and privacy review of the consent text and retention period; automated deletion at the retention date.
7. **Account security.** Login rate limiting and lockout, plus a password reset flow (or SSO, see P1).

### P1: integration and scale (R3)
1. SSO (Google Workspace or Microsoft Entra) with MFA.
2. Email/Slack notification delivery, and per-user subscriptions and saved searches stored in the database.
3. Push to the recommendation engine (webhook on publication) and per-channel API keys with scoped views.
4. Record editor screens for creating and editing products, rules and calls directly; today editing goes through discovery candidates or imports.
5. Bulk operations, editor assignment and scheduled review reminders per owner.
6. Ledger-driven importer for new workbook layouts (configurable mapping UI).
7. Assisted extraction of eligibility text into draft rules. Outputs stay drafts and need human approval.
8. Shareable shortlist export for an SME (PDF), with the disclaimer.
9. FX table with source and date, for cross-currency amount checks.

### P2: later
- Partner portal and SME self-service with consent flows.
- Multi-language UI and source parsing (French, Portuguese, Swahili).
- Advanced personalisation, and learning from referral outcomes.
- Object storage for large snapshots and PDFs.

## 3. Assumptions, dependencies, blockers

| Type | Item |
|---|---|
| Assumption | The PRD v2 initial targets (2-day triage, p95 search < 2 s, match < 5 s) apply. Performance has not been load-tested; at demo scale, pages render in well under a second locally |
| Assumption | AMI palette (#A83150, #008C92, #EB8D32) until official design assets arrive |
| Assumption | Kenya (KE), Ghana, Uganda, Rwanda, Nigeria and South Africa are "in scope" countries in reference data; Tanzania and Ethiopia are listed but out of scope. Change in Admin |
| Dependency | Hosting decision, budget and maintainer (PRD §17) |
| Dependency | Named verifiers and publishers per country |
| Dependency | Recommendation-engine schema confirmation (draft contract in `api_contract.md`) |
| Dependency | Historic research files from country leads (list below) |
| Blocker (this environment) | Network policy blocks funder websites → no live crawl, no page-level verification |
| Blocker (this environment) | No Docker daemon → container build not tested |
| Blocker | Code is not yet in a GitHub repository. This session cannot create repositories, so a new repo must be created and connected |

## 4. Country coverage and research backlog

| Country | What exists now | Next step |
|---|---|---|
| Kenya | 20 institutions / 29 products from the 2026 workbook, all unverified; 6 Jiinue delivery partners as research leads | Own research pass (below) |
| Ghana | 5 institutions from V0 (CapPlus), 2 minimal products, 3 product-research tasks | Verify licence categories and products; extend to other Ghanaian lenders |
| Uganda, Rwanda, South Africa, Nigeria | Only multi-country products (TEF, TLcom, Mastercard FRP, Acumen) mapped from Kenya rows, unverified | Request historic research (Hatana, IWOW/BEEP, Emerge, Value for Her) and plan country passes |
| Tanzania, Ethiopia | Listed, out of scope | — |

**Historic research to request (PRD §6):** Hatana (Rwanda), IWOW and BEEP (Uganda), Kenya finance linkage, Emerge (South Africa), Value for Her (check Nigeria coverage), Siya's Kenya research, other material from country leads, Andrea, Alvin and SPMs.

### Proposed Kenya research pass (awaiting your go-ahead)
- **Scope by category:**
  - SME products from commercial banks and microfinance banks
  - SACCOs
  - licensed digital lenders
  - asset finance and PAYGo providers
  - trade and invoice finance
  - government funds
  - guarantee schemes
  - grants and challenge funds
  - impact investors
  - venture capital
  - accelerator-linked finance
- **Target:** about 60–80 institutions in the first pass. The 24 workbook rows are treated as leads.
- **Method:**
  - For each funder, read the official page and record the URL, the excerpt and the date read.
  - Each finding enters the discovery inbox as a candidate. A reviewer verifies it and a publisher approves it.
  - Web search results are leads only.
- **Needs:**
  - Network access to official funder domains (added per domain, in batches).
  - Your confirmation of the category scope and the first-pass size.
