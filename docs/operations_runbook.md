# Operations runbook

For the A2F product owner, platform admin and engineering owner. Roles and cadences are provisional until named people sign off (see the decision register).

## 1. Roles and permissions

| Role | Can | Cannot |
|---|---|---|
| admin | Everything, including users, API keys, taxonomies, imports, source approval | — (break-glass: can verify and publish the same record; review this exception) |
| analyst | Add/edit draft records, add sources, run sources, triage candidates, request verification | Verify, publish, approve rules, see SME profiles |
| reviewer (country / domain verifier) | Verify records and candidates against primary evidence; reject unsupported claims | Publish, approve rules, see SME profiles |
| publisher (A2F product owner) | Publish records, approve discovery candidates, approve/reject rules, manage programme views, read audit | Verify the same record they publish; see SME profiles |
| advisor (programme team) | Search, shortlist, compare, create consented SME profiles, run matches, export approved records | Change catalogue facts; see other advisors' SMEs |
| external_viewer (future partner) | Published, verified, non-demo records only | Anything internal: drafts, discovery, sources, SME data |

The full permission matrix is shown under Admin → Users & roles, generated from `a2f/auth.py`. The database enforces:
- SME privacy (row-level security)
- external visibility
- "no publish without verification"
- "no open status without a verification date"
- append-only audit
- no deletes of catalogue rows

## 2. RACI

| Activity | Responsible | Accountable | Consulted | Informed |
|---|---|---|---|---|
| Roadmap, scope, releases | Solutions Lead | A2F product owner | Programme leads | All users |
| Source coverage & research priorities | Country leads, A2F operations | A2F product owner | Analysts | Reviewers |
| New source onboarding (terms/robots check) | Analyst | Platform admin | Engineering owner | Reviewers |
| Triage of discoveries (≤ 2 working days) | Analyst | A2F operations | — | Reviewers |
| Verification against primary source | Country / domain reviewer | A2F operations | Funder (direct contact) | Publisher |
| Publication and rule approval | Publisher | A2F product owner | Reviewer | Advisors |
| Disputed eligibility | Reviewer | A2F product owner | Funder, legal if needed | Advisors |
| Connector reliability, parser fixes | Engineering owner | Engineering owner | Analyst | Platform admin |
| Privacy, security, external access | Governance / IT approver | AMI governance | Engineering owner | Product owner |
| Programme views and referral feedback | Programme leads | A2F product owner | Advisors | Publisher |

## 3. Standard operating procedures

### 3.1 Daily (analyst)
1. Dashboard: check source health and new discoveries.
2. Discovery inbox → **Discovered**. For each candidate:
   - **Reject** with a reason if irrelevant or a duplicate.
   - **Triage** if relevant.
   - **Edit** the extracted fields if the parser got something wrong.
   - **Request verification**, saying what the reviewer should check.
3. Notifications: act on `parser_drift` and `source_failure`. Fix the parser configuration or raise it with the engineering owner.

### 3.2 Verification (reviewer)
1. Open the official funder page or document yourself. Aggregators, news and search results are leads, not evidence.
2. Record the official URL, the **exact excerpt** you relied on, the evidence type and (for products and calls) the current availability the source states.
3. If the source does not state availability, choose "Not stated". Never mark something open without a dated statement.
4. Check the encoded rules on the product page against the excerpt. Note anything wrong for the publisher.

### 3.3 Publication (publisher, a different person from the verifier)
1. Product page → review the evidence and rules.
2. Approve each rule, setting its basis honestly:
   - **published:** the source says exactly this.
   - **interpreted:** the encoding approximates the source.
   - **assumed:** there is no basis.
   Only published-basis approved hard rules can exclude SMEs.
3. Publish with a rationale. A version snapshot, an audit entry and stale flags on earlier match runs are created automatically.
4. Use Suspend / Retire / Superseded instead of deleting. Closed calls stay searchable.

### 3.4 Change detected
A crawler `change` candidate shows before/after values. The published record is untouched. Follow the reviewer → publisher steps, and approval applies the change and increments the version.

### 3.5 Deadline passed
The hourly sweep marks live calls past their closing date as **presumed expired** and creates an `expiry` review task. A reviewer confirms on the official page, and the publisher approves closure. The sweep never records a closure by itself.

### 3.6 Source unreachable
- After one failure, the source shows `degraded` / `failing` / `blocked` and a notification is raised.
- After three consecutive failures, a `source_issue` task opens in the inbox.
- Check the site manually. A dead link is not evidence that an opportunity closed. Approving the task deactivates the source.

### 3.7 Adding a country or programme (no schema change)
- **Country:** Admin → Taxonomies → Add a country. Add sub-national location tags under the `location_tag` taxonomy if products restrict geography.
- **Programme:** Programme views → New programme view (saved filter by countries, sectors, target groups, instruments). No records are copied.
- **New instrument or institution type:** Admin → Taxonomies → add a term.

### 3.8 Importing a legacy workbook
- Admin → Imports → upload. Recognised layouts today: V0 concept and Kenya Directory 2026. New layouts need a crosswalk mapping file in `a2f/importers/mappings/` (an engineering task).
- Re-uploading an identical file does nothing.
- Review rows marked `needs_review` in the ledger view.

## 4. Review cadences (provisional)

| Record | Re-verify every | Trigger |
|---|---|---|
| Time-bound call | 30 days, and before any deadline within 45 days | Stale and closing-soon notifications |
| Product | 90 days | Stale notification |
| Institution | 180 days | Stale notification |
| Source parser | When drift is flagged; spot-check quarterly | Parser drift notification |
| Coverage audit | Quarterly per in-scope country | Product owner |

Higher-risk records may need shorter cycles: government funds with budget-dependent windows, challenge funds and digital credit limits.

## 5. Source onboarding checklist (admin)

1. **Official source.** The URL is on the funder's own domain, or an official partner portal it links to.
2. **robots.txt and terms.** Read robots.txt and the site terms, and record what you checked in the approval note. The crawler also enforces robots.txt on every run.
3. **No restricted content.** No login, paywall or CAPTCHA is involved. If any is, do not add the source; use manual checks.
4. **Connector settings:**
   - Connector type: listing page, single page, RSS or JSON API.
   - Parser configuration, for example:
     ```json
     {"item_selector": ".opportunity", "min_items": 1,
      "fields": {"title": "h3", "url": "h3 a@href", "closes_at_text": ".deadline",
                 "amount_text": ".amount", "status_text": ".status", "eligibility_text": ".eligibility"}}
     ```
     For RSS: `{"include_keywords": ["grant", "call for"], "min_items": 0}`. For a single watched page: `{"fields": {"title": "h1", "amount_text": ".loan-amount", "closes_at_text": ".deadline"}}`.
   - Cadence: daily is enough for most funders. Use 6-hourly only for sources with short windows.
   - Politeness: at least 10 seconds between requests to the same domain.
5. **First run.** Queue a run and check the run log. If the run reports parser drift, adjust the selectors.

## 6. Deployment

**Status: the Docker files are written but have not been built or run** (no Docker daemon in the build environment). Validate them on the target host before relying on them.

1. **Hosting.** Pick one host with:
   - a managed PostgreSQL 16 (encryption at rest, automated daily backups, point-in-time recovery if available)
   - a container host or VM for two processes, `web` and `worker`
   - a TLS-terminating reverse proxy or load balancer
2. **Secrets.** Keep secrets in the host's secret manager, never in the repository:
   - `A2F_SECRET_KEY`
   - both database URLs with their passwords
3. **Database setup.** Create the `a2f_owner` and `a2f_app` roles (`scripts/docker_init_roles.sh` shows the SQL), then run:
   - `alembic upgrade head` as the owner role
   - `python -m a2f.cli seed-reference && python -m a2f.cli seed-decisions`
4. **First admin.** Create it with `python -m a2f.cli create-user … --role admin`. Do **not** run `seed-demo-users` in production; it refuses when `A2F_ENV=production`.
5. **Start the processes:**
   - web: `uvicorn a2f.web.app:app --host 0.0.0.0 --port 8000 --proxy-headers`
   - worker: `python -m a2f.cli worker`
   Both should restart automatically on failure.
6. **Health checks:**
   - Point the uptime check at `GET /healthz` (database reachable, late jobs count, last job time).
   - Alert if `late_jobs > 0` for more than 30 minutes, or if the last job finished more than 2 hours ago. Either means the scheduler has stopped.
7. **Upgrades.** Take a backup, run `alembic upgrade head`, then restart web and worker.

### Keeping scheduled monitoring alive
- **The worker is the scheduler.** If it stops, no sources are checked and no sweeps run.
- **Run one or more workers.** Jobs use `FOR UPDATE SKIP LOCKED`, so extra workers are safe.
- **Stuck jobs recover themselves.** A job left `running` for 15 minutes or more by a crashed worker returns to the queue automatically.
- **Retries back off and then stop.** Failed jobs retry at 1, 2 and 4 minutes, then go `dead` with a critical notification.

## 7. Backups and restore

- **Database provider backups:** the primary mechanism.
- **Logical backup:**
  ```bash
  scripts/backup.sh /secure/backup/dir
  ```
  This writes a `pg_dump` custom-format file plus a SHA-256 checksum. Encrypt it and store it off-host.
- **Restore test:**
  ```bash
  scripts/restore_check.sh <dump>
  ```
  This restores into a scratch database and compares row counts for key tables. It ran successfully in this build environment (all checked tables matched). Repeat it monthly.
- **Restore procedure:** stop web and worker, restore into a new database, point the URLs at it, run `alembic upgrade head`, start the processes, then check `/healthz` and a sample of records.

## 8. Incidents and corrections

- **Wrong published fact.** The publisher suspends the record right away (it leaves external views and the feed). The reviewer re-verifies, and the publisher republishes with a rationale. Advisors with stale runs see the banner.
- **Data or privacy incident.** Revoke the affected API keys and disable the users, export the audit log for the period, and inform the AMI governance approver.
- **Source complaint from a publisher.** Deactivate the source at once and record the reason in its terms note.

## 9. Cost and infrastructure assumptions

No prices are quoted here. Confirm current pricing with the chosen provider.

- **Initial scale:** a few hundred institutions, low thousands of products and calls, a few hundred sources, tens of internal users.
- **Small footprint:** one small VM or container service (around 1–2 vCPU and 2–4 GB RAM covers web and worker at this scale), plus a small managed Postgres (around 10–20 GB of storage including snapshots). Validate these sizes with a load test before launch.
- **Bandwidth:** daily checks of a few hundred pages are negligible.
- **Optional services, not configured:** email (SMTP) and Slack webhooks for notifications, object storage for large source snapshots (snapshots are currently stored in Postgres as text, capped at 500 KB each), and an SSO identity provider.
- **People cost is the main ongoing cost:**
  - analyst triage time
  - reviewer verification time: plan roughly 15–30 minutes per product verification, as an assumption to measure in the R2 pilot
  - an engineering owner for parser maintenance
