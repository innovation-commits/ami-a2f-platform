"""One-step, idempotent database bootstrap for hosted deployments (e.g. Vercel + Neon).

Runs with the provider's owner credentials, under a Postgres advisory lock so concurrent cold starts do not race:
  1. create / update the least-privilege runtime role `a2f_app` (password from A2F_APP_DB_PASSWORD)
  2. alembic upgrade head
  3. reference data + decision register
  4. import the legacy workbooks in data/legacy (skipped if already imported)
  5. demo users + DEMO catalogue, only when A2F_ENV != production and A2F_DEMO_PASSWORD is set;
     in production any earlier DEMO records and demo users are removed
  6. first admin user, when A2F_ADMIN_EMAIL and A2F_ADMIN_PASSWORD are set and no such user exists
Every step is safe to repeat.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy import text

from a2f.config import get_settings

log = logging.getLogger("a2f.bootstrap")
ROOT = Path(__file__).resolve().parents[1]
LOCK_KEY = 70411
STATE: dict = {"status": "not_run"}
RETRY_SECONDS = 60


def _ensure_app_role(conn, password: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_\-\.~!@#%^*+=]{16,128}", password):
        raise RuntimeError("A2F_APP_DB_PASSWORD must be 16-128 characters without quotes or spaces")
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'a2f_app'")).scalar()
    verb = "ALTER" if exists else "CREATE"
    conn.execute(text(f"{verb} ROLE a2f_app WITH LOGIN PASSWORD '{password}'"))
    return "updated" if exists else "created"


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")


def run_bootstrap() -> dict:
    s = get_settings()
    from a2f.db import engine, system_session
    out: dict = {}
    with engine(owner=True).connect() as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_KEY})
        lock_conn.commit()
        try:
            if s.app_db_password:
                with engine(owner=True).begin() as c:
                    out["app_role"] = _ensure_app_role(c, s.app_db_password)
            _migrate()
            out["migrations"] = "head"

            from a2f.reference.seed import load_reference
            with system_session(owner=True) as db:
                out["reference"] = load_reference(db)
            from a2f.cli import cmd_seed_decisions
            cmd_seed_decisions(None)

            from a2f.importers.workbooks import import_workbook
            imports = []
            for f in sorted(p for p in (ROOT / "data" / "legacy").glob("*.xls*") if p.suffix.lower() in (".xls", ".xlsx", ".xlsm")):
                with system_session(owner=True) as db:
                    r = import_workbook(db, f, actor="bootstrap")
                imports.append({"file": f.name, "skipped": bool(r.get("skipped")), "batch_id": r.get("batch_id")})
            out["imports"] = imports

            from a2f.reference.enrichment import apply_enrichment
            with system_session(owner=True) as db:
                out["enrichment"] = apply_enrichment(db)

            if not s.is_production and s.demo_password:
                from a2f.cli import cmd_seed_demo_users
                from a2f.demo import seed_demo_catalogue
                cmd_seed_demo_users(None)
                with system_session(owner=True) as db:
                    out["demo_catalogue"] = seed_demo_catalogue(db)
                from a2f.governance.freshness import run_all_sweeps
                with system_session(owner=True) as db:
                    run_all_sweeps(db)

            if s.is_production:
                from a2f.demo import purge_demo
                with system_session(owner=True) as db:
                    if db.scalar("SELECT count(*) FROM app_user WHERE is_demo") or db.scalar("SELECT count(*) FROM institution WHERE is_demo"):
                        out["demo_purged"] = purge_demo(db)

            if s.admin_email and s.admin_password:
                from a2f.auth import hash_password
                with system_session(owner=True) as db:
                    if not db.scalar("SELECT 1 FROM app_user WHERE email = :e", e=s.admin_email.lower()):
                        uid = db.scalar("INSERT INTO app_user(email, display_name, role, password_hash) VALUES (:e, 'Administrator', 'admin', :h) RETURNING user_id",
                                        e=s.admin_email.lower(), h=hash_password(s.admin_password))
                        db.audit("user.create_bootstrap", "app_user", uid, {"role": "admin"})
                        out["admin"] = "created"
                    else:
                        out["admin"] = "exists"
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock_conn.commit()
    return out


def ensure_bootstrapped() -> dict:
    """Run once per process when A2F_AUTO_BOOTSTRAP is on. Failures are recorded, not raised, and shown on /healthz."""
    import time
    if STATE["status"] in ("ok", "running"):
        return STATE
    if STATE["status"] == "failed" and time.monotonic() - STATE.get("at", 0) < RETRY_SECONDS:
        return STATE
    STATE["status"] = "running"
    try:
        STATE.update(status="ok", result=run_bootstrap(), error=None)
    except Exception as e:  # noqa: BLE001
        log.exception("bootstrap failed")
        STATE.update(status="failed", error=f"{e.__class__.__name__}: {str(e)[:300]}", at=time.monotonic())
    return STATE


def needs_bootstrap() -> bool:
    import time
    return STATE["status"] == "not_run" or (STATE["status"] == "failed" and time.monotonic() - STATE.get("at", 0) >= RETRY_SECONDS)
