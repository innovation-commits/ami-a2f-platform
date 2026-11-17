"""Notifications. In-app inbox is always on. Email/Slack are recorded as undelivered until configured."""
from __future__ import annotations

from a2f.db import DB


def notify(db: DB, kind: str, title: str, dedupe_key: str, recipient_role: str = "analyst", severity: str = "info",
           body: str | None = None, entity_type: str | None = None, entity_id: str | None = None) -> bool:
    """Insert once per dedupe_key; returns True if a new notification was created (idempotent re-runs create nothing)."""
    n = db.exec("""INSERT INTO notification(kind, severity, title, body, entity_type, entity_id, recipient_role, dedupe_key)
                   VALUES (:k, :s, :t, :b, :et, :eid, :r, :d) ON CONFLICT (dedupe_key) DO NOTHING""",
                k=kind, s=severity, t=title[:300], b=body, et=entity_type, eid=entity_id, r=recipient_role, d=dedupe_key)
    return n > 0
