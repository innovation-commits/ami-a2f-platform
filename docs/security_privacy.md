# Security and privacy notes

## Controls implemented and tested

| Control | How | Tested by |
|---|---|---|
| Authentication | Argon2 password hashes; signed, HTTP-only session cookie (8 h, SameSite=Lax, Secure in production); API keys stored as SHA-256 hashes | `test_web_rbac.py` |
| Server-side authorisation | Every endpoint declares a capability; matrix in `a2f/auth.py` | `test_web_rbac.py`, `test_governance_security.py` |
| Database-layer access | Postgres row-level security keyed to the request's role and user: SME profiles and match runs visible only to the creating advisor and admins; discovery queue internal only; external viewers see published non-demo records only | `test_governance_security.py` |
| Least-privilege DB role | The app connects as `a2f_app`: no DELETE on catalogue tables, INSERT-only on `audit_log`. Migrations and imports use `a2f_owner` | `test_runtime_role_cannot_delete_records_or_rewrite_audit` |
| Integrity constraints | Cannot publish unverified records; cannot mark open/upcoming/rolling without a verification date; SME profile requires consent; taxonomy values validated | `test_database_blocks_publishing…`, `test_sme_profile_requires_consent`, `test_taxonomy_enforced_by_database` |
| Separation of duties | Verifier cannot publish/approve the same record (admin exception) | `test_four_eyes_on_publish`, discovery flow test |
| CSRF | Per-session token required on every form POST and htmx request | `test_csrf_required` |
| Security headers | CSP (self only), X-Frame-Options DENY, nosniff, Referrer-Policy | manual check |
| Audit | Logins (incl. failures), every review, publication, export, match run, admin change | `test_actions_are_audited` |
| Responsible crawling | robots.txt enforced per run, per-domain rate limit, identifying User-Agent, size/time caps, no login/CAPTCHA/paywall handling, only admin-approved sources | `test_discovery.py` |

## Privacy (SME data)

- **Data minimisation.** Profiles use a label code, not the business name. The attribute dictionary marks personal fields (founder age, nationality).
- **Consent.** Profiles cannot be stored without a consent flag, timestamp and consent text version (`consent-v1-2026-11`). The consent text is shown on the form.
- **Retention.** Each profile has a `retention_until` date (default 365 days). **Automated deletion at that date is not implemented yet (P1).** Until it is, an admin must purge expired profiles manually with the owner role.
- **No leakage into the catalogue.** Exports, the approved-products feed and external views never include SME profiles, match runs, internal contacts or demo records. The `include_unverified` match scope is internal only.
- **Legal review needed.** The consent text, retention period and cross-programme access rules need review under the data-protection law of each country of operation (for example, Kenya's Data Protection Act 2019) before real SME data is entered. This build has not had a legal review.

## Known gaps (also in the backlog)

- No SSO/MFA yet (local passwords only). Use strong passwords and plan SSO before wider rollout.
- No password reset flow or account lockout after failed logins. Rate limiting on login is still to do.
- Saved explorer views and the shortlist live in the session cookie.
- Source snapshots are stored in the database as text and are not encrypted separately; rely on encryption at rest from the database provider.
- The dependency versions are pinned but have not been scanned for vulnerabilities in this environment.
- TLS is the reverse proxy's job; the app does not terminate TLS itself.
