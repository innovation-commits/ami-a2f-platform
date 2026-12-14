# Deploying on Vercel

The app runs on Vercel as one Python function (FastAPI preset, entry point `app.py`). The database is a Postgres added from the Vercel Marketplace (Neon). Facts about Vercel below come from Vercel's documentation, checked on 14 December 2026.

## How it maps

| Platform piece | On Vercel |
|---|---|
| Web app | `app.py` → `a2f.web.app:app`, settings in `vercel.json` (max duration 300 s, tests/docs excluded from the bundle) |
| Background worker | Vercel Cron calls `GET /internal/cron/tick` with `Authorization: Bearer $CRON_SECRET`. It schedules due source checks and sweeps, then runs queued jobs for up to 240 s |
| Database | Neon from the Marketplace. Neon injects `DATABASE_URL` (pooled) and `DATABASE_URL_UNPOOLED`. The app derives its own least-privilege connection from them |
| Migrations, reference data, workbook import, demo data | Run automatically on the first request after each deploy (`A2F_AUTO_BOOTSTRAP=1`), under a database lock. Every step is idempotent. Status is shown on `/healthz` |

## Schedule frequency

`vercel.json` runs the tick once a day at 05:00 UTC (08:00 in Nairobi). That fits the Hobby plan, which Vercel's cron docs limit to once per day. On Pro the schedule can run as often as every minute. Change `schedule` in `vercel.json` to, say, `"0 */2 * * *"` for every two hours.

## Environment variables

| Name | Value | Notes |
|---|---|---|
| `A2F_SECRET_KEY` | long random string | Signs session cookies. Sensitive |
| `A2F_APP_DB_PASSWORD` | 16–128 chars, letters/digits/`-_.~!@#%^*+=` | Password for the `a2f_app` runtime role the bootstrap creates. Sensitive |
| `CRON_SECRET` | 16+ random chars | Vercel sends it to the cron endpoint. Sensitive |
| `A2F_AUTO_BOOTSTRAP` | `1` | Turns on automatic setup |
| `A2F_ENV` | `demo` (pilot) or `production` | `production` refuses demo users and demo data |
| `A2F_DEMO_PASSWORD` | 10+ chars | Demo only: one login per role, `<role>@demo.a2f.local` |
| `A2F_ADMIN_EMAIL`, `A2F_ADMIN_PASSWORD` | your admin login | Optional; created once if missing |
| `DATABASE_URL`, `DATABASE_URL_UNPOOLED` | set by the Neon integration | Do not edit |

## Security notes specific to this setup

- The function has the database owner credentials (needed for automatic migrations). Before a clean production launch, consider removing `DATABASE_URL_UNPOOLED` from runtime and running migrations from a protected CI job instead.
- Requests still run as the least-privilege `a2f_app` role, so row-level security applies.
- Turn `A2F_AUTO_BOOTSTRAP` off once the schema is stable if you prefer migrations to run only on purpose.

## Checks after a deploy

1. Open `/healthz`. It should show `"status": "ok"` and `"bootstrap": {"status": "ok"}`.
2. Log in with a demo user, or with your admin login.
3. Vercel dashboard → project → Cron Jobs: confirm the tick is listed. Use "Run" to trigger it once.
