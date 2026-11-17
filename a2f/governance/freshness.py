"""Freshness and deadline sweeps. Run hourly by the scheduler; safe to re-run (notifications are de-duplicated).

A passed deadline is flagged as 'presumed expired, verification pending' and queued for review. The sweep never
records an authoritative closure (PRD §8.3).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

from a2f.config import get_settings
from a2f.db import DB
from a2f.governance.notify import notify


def deadline_sweep(db: DB, today: date | None = None) -> dict:
    today = today or date.today()
    s = get_settings()
    expired = db.all("""SELECT * FROM opportunity_call WHERE application_status IN ('open','upcoming','rolling')
                        AND closes_at IS NOT NULL AND closes_at < :t""", t=today)
    for c in expired:
        db.exec("UPDATE opportunity_call SET application_status = 'presumed_expired' WHERE call_id = :c", c=c["call_id"])
        key = f"expiry:{c['call_id']}:{c['closes_at']}"
        db.exec("""INSERT INTO discovery_candidate(origin, kind, entity_type, matched_entity_id, candidate_url, extracted, proposed_changes,
                       dedupe_key, content_hash, status, reviewer_note)
                   VALUES ('crawler', 'expiry', 'call', :c, :u, CAST(:x AS jsonb), CAST(:d AS jsonb), :k, :h, 'needs_verification', :n)
                   ON CONFLICT DO NOTHING""",
                c=c["call_id"], u=c["official_url"], x=json.dumps({"title": c["name"], "closes_at": str(c["closes_at"])}),
                d=json.dumps({"application_status": {"before": c["application_status"], "after": "closed"}}), k=key,
                h=hashlib.sha256(key.encode()).hexdigest()[:16],
                n="Deadline passed. Presumed expired pending verification; confirm on the official page before closing.")
        notify(db, "presumed_expired", f"Deadline passed: {c['name']}", key, "reviewer", "warning",
               f"Closing date {c['closes_at']} has passed. Marked presumed expired; verification pending.", "call", c["call_id"])
    soon = db.all("""SELECT c.*, (c.last_verified_at IS NOT NULL AND c.verification_status = 'verified') AS verified
                     FROM opportunity_call c WHERE c.closes_at BETWEEN :t AND :t2
                     AND c.application_status NOT IN ('closed','presumed_expired')""",
                  t=today, t2=today + timedelta(days=s.closing_soon_days))
    n_soon = 0
    for c in soon:
        days = (c["closes_at"] - today).days
        if c["verified"]:
            title = f"Closing in {days} days: {c['name']}"
            role, sev = "advisor", "warning" if days <= 14 else "info"
        else:
            title = f"Unverified call with stated deadline in {days} days: {c['name']}. Verify now"
            role, sev = "reviewer", "warning"
        n_soon += notify(db, "closing_soon", title, f"soon:{c['call_id']}:{c['closes_at']}:{'v' if c['verified'] else 'u'}", role, sev,
                         c.get("window_note"), "call", c["call_id"])
    return {"presumed_expired": len(expired), "closing_soon_notices": n_soon}


def stale_sweep(db: DB, today: date | None = None) -> dict:
    today = today or date.today()
    s = get_settings()
    out = {}
    for etype, table, key, days in (("call", "opportunity_call", "call_id", s.stale_days_call),
                                    ("product", "finance_product", "product_id", s.stale_days_product),
                                    ("institution", "institution", "institution_id", s.stale_days_institution)):
        name_col = "display_name" if etype == "institution" else "name"
        rows = db.all(f"""SELECT {key} AS id, {name_col} AS name, last_verified_at FROM {table}
                          WHERE publication_state = 'published' AND NOT is_demo
                          AND (last_verified_at IS NULL OR last_verified_at < :cut)""", cut=today - timedelta(days=days))
        for r in rows:
            notify(db, "stale_record", f"Re-verification due ({days}-day policy): {r['name']}",
                   f"stale:{etype}:{r['id']}:{today.isoformat()[:7]}", "reviewer", "warning",
                   f"Last verified {r['last_verified_at']}", etype, r["id"])
        out[etype] = len(rows)
    return out


def review_sla_sweep(db: DB, today: date | None = None) -> dict:
    """PRD target: new discoveries triaged within 2 working days of capture."""
    today = today or date.today()
    cutoff = today - timedelta(days=4 if today.weekday() < 2 else 2)   # approximate 2 working days
    rows = db.all("""SELECT candidate_id, extracted FROM discovery_candidate WHERE status = 'discovered' AND origin = 'crawler'
                     AND created_at::date <= :c""", c=cutoff)
    for r in rows:
        notify(db, "review_due", f"Triage overdue: {r['extracted'].get('title')}", f"sla:{r['candidate_id']}", "analyst", "warning",
               None, "candidate", r["candidate_id"])
    return {"overdue_triage": len(rows)}


def source_health_sweep(db: DB, today: date | None = None) -> dict:
    rows = db.all("""SELECT * FROM source WHERE active AND cadence_minutes IS NOT NULL
                     AND (last_success_at IS NULL OR last_success_at < now() - make_interval(mins => cadence_minutes * 3))""")
    for r in rows:
        notify(db, "source_failure", f"Source not refreshed for 3+ cycles: {r['name']}", f"silent:{r['source_id']}:{date.today()}",
               "analyst", "warning", r["last_error"], "source", r["source_id"])
    return {"silent_sources": len(rows)}


def run_all_sweeps(db: DB, today: date | None = None) -> dict:
    return {"deadlines": deadline_sweep(db, today), "stale": stale_sweep(db, today),
            "review_sla": review_sla_sweep(db, today), "source_health": source_health_sweep(db, today)}
