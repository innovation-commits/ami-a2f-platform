"""Command-line entry points: `python -m a2f.cli <command>`."""
from __future__ import annotations

import argparse
import csv
import json
import sys

from a2f.auth import hash_password, new_api_key
from a2f.config import get_settings
from a2f.db import session, system_session


def cmd_seed_reference(_a):
    from a2f.reference.seed import load_reference
    with system_session(owner=True) as db:
        print(json.dumps(load_reference(db)))


def cmd_seed_decisions(_a):
    import yaml
    from pathlib import Path
    data = yaml.safe_load((Path(__file__).parent / "reference" / "decisions.yaml").read_text())
    with system_session(owner=True) as db:
        n = 0
        for d in data:
            if not db.scalar("SELECT 1 FROM decision_log WHERE topic = :t", t=d["topic"]):
                db.exec("INSERT INTO decision_log(topic, decision, status, rationale, owner_role) VALUES (:t, :d, :s, :r, :o)",
                        t=d["topic"], d=d["decision"], s=d["status"], r=d.get("rationale"), o=d.get("owner_role"))
                n += 1
    print(f"decisions added: {n}")


def cmd_enrich(_a):
    from a2f.reference.enrichment import apply_enrichment
    with system_session(owner=True) as db:
        print(json.dumps(apply_enrichment(db)))


def cmd_create_user(a):
    with system_session(owner=True) as db:
        uid = db.scalar("""INSERT INTO app_user(email, display_name, role, password_hash) VALUES (:e, :n, :r, :h)
                           ON CONFLICT (email) DO UPDATE SET role = EXCLUDED.role, password_hash = EXCLUDED.password_hash
                           RETURNING user_id""",
                        e=a.email.lower(), n=a.name, r=a.role, h=hash_password(a.password))
        db.audit("user.create_cli", "app_user", uid, {"role": a.role})
        print(uid)


def cmd_seed_demo_users(_a):
    s = get_settings()
    if s.is_production:
        sys.exit("Refusing to create demo users in production.")
    if not s.demo_password or len(s.demo_password) < 10:
        sys.exit("Set A2F_DEMO_PASSWORD (10+ characters) to create demo users.")
    with system_session(owner=True) as db:
        for role in ("admin", "analyst", "reviewer", "publisher", "advisor", "external_viewer"):
            db.exec("""INSERT INTO app_user(email, display_name, role, password_hash, is_demo) VALUES (:e, :n, :r, :h, true)
                       ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash, role = EXCLUDED.role""",
                    e=f"{role.replace('_', '-')}@demo.a2f.local", n=f"Demo {role.replace('_', ' ')}", r=role,
                    h=hash_password(s.demo_password))
        print("demo users: <role>@demo.a2f.local (e.g. admin@demo.a2f.local, external-viewer@demo.a2f.local)")


def cmd_seed_demo_catalogue(_a):
    from a2f.demo import seed_demo_catalogue
    with system_session(owner=True) as db:
        print(json.dumps(seed_demo_catalogue(db)))


def cmd_import(a):
    from a2f.importers.workbooks import import_workbook
    for f in a.files:
        with system_session(owner=True) as db:
            print(json.dumps(import_workbook(db, f, actor=a.actor), indent=1, default=str))


def cmd_reconciliation(a):
    with system_session(owner=True) as db:
        rows = db.all("""SELECT file_name, sheet_name, disposition, count(*) AS n FROM import_ledger
                         GROUP BY 1,2,3 ORDER BY 1,2,3""")
        for r in rows:
            print(f"{r['file_name'][:40]:40} | {r['sheet_name'][:30]:30} | {r['disposition']:12} | {r['n']}")
        if a.csv:
            led = db.all("SELECT * FROM import_ledger ORDER BY file_name, sheet_name, created_at")
            with open(a.csv, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(led[0].keys()))
                w.writeheader()
                for r in led:
                    w.writerow({k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
            print(f"ledger written to {a.csv}")


def cmd_api_key(a):
    raw, h = new_api_key()
    with system_session(owner=True) as db:
        kid = db.scalar("INSERT INTO api_key(label, role, key_hash) VALUES (:l, :r, :h) RETURNING key_id", l=a.label, r=a.role, h=h)
    print(f"{kid}: {raw}   (shown once; store it in the consuming system's secret store)")


def cmd_run_source(a):
    from a2f.discovery.pipeline import run_source
    with system_session() as db:
        print(json.dumps(run_source(db, a.source_id, force=True), default=str, indent=1))


def cmd_worker(a):
    from a2f.jobs.worker import run_worker
    run_worker(once=a.once, tick_seconds=a.tick)


def cmd_sweeps(_a):
    from a2f.governance.freshness import run_all_sweeps
    with system_session() as db:
        print(json.dumps(run_all_sweeps(db), default=str))


def main(argv=None):
    p = argparse.ArgumentParser(prog="a2f")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed-reference").set_defaults(f=cmd_seed_reference)
    sub.add_parser("seed-decisions").set_defaults(f=cmd_seed_decisions)
    sub.add_parser("enrich").set_defaults(f=cmd_enrich)
    u = sub.add_parser("create-user")
    u.add_argument("--email", required=True); u.add_argument("--name", required=True)
    u.add_argument("--role", required=True); u.add_argument("--password", required=True)
    u.set_defaults(f=cmd_create_user)
    sub.add_parser("seed-demo-users").set_defaults(f=cmd_seed_demo_users)
    sub.add_parser("seed-demo-catalogue").set_defaults(f=cmd_seed_demo_catalogue)
    i = sub.add_parser("import"); i.add_argument("files", nargs="+"); i.add_argument("--actor", default="cli-import")
    i.set_defaults(f=cmd_import)
    r = sub.add_parser("reconciliation"); r.add_argument("--csv"); r.set_defaults(f=cmd_reconciliation)
    k = sub.add_parser("api-key"); k.add_argument("--label", required=True); k.add_argument("--role", default="external_viewer")
    k.set_defaults(f=cmd_api_key)
    s = sub.add_parser("run-source"); s.add_argument("source_id"); s.set_defaults(f=cmd_run_source)
    w = sub.add_parser("worker"); w.add_argument("--once", action="store_true"); w.add_argument("--tick", type=float, default=30)
    w.set_defaults(f=cmd_worker)
    sub.add_parser("sweeps").set_defaults(f=cmd_sweeps)
    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
