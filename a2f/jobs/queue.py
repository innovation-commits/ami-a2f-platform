"""Durable job queue stored in Postgres (no Redis needed).

* enqueue() is idempotent on idempotency_key.
* claim() uses FOR UPDATE SKIP LOCKED so several workers can run safely.
* Failures retry with exponential backoff up to max_attempts, then become 'dead' and raise a notification.
* Jobs locked longer than STUCK_MINUTES (crashed worker) are returned to the queue.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from a2f.db import DB
from a2f.governance.notify import notify

STUCK_MINUTES = 15
BASE_BACKOFF_SECONDS = 60


def enqueue(db: DB, job_type: str, payload: dict, key: str, run_after: datetime | None = None, max_attempts: int = 4) -> str | None:
    return db.scalar("""INSERT INTO job(job_type, payload, idempotency_key, run_after, max_attempts)
                        VALUES (:t, CAST(:p AS jsonb), :k, coalesce(:ra, now()), :m)
                        ON CONFLICT (idempotency_key) DO NOTHING RETURNING job_id""",
                     t=job_type, p=json.dumps(payload), k=key, ra=run_after, m=max_attempts)


def claim(db: DB, worker: str) -> dict | None:
    db.exec("""UPDATE job SET status = 'queued', locked_at = NULL, locked_by = NULL
               WHERE status = 'running' AND locked_at < now() - make_interval(mins => :m)""", m=STUCK_MINUTES)
    return db.one("""UPDATE job SET status = 'running', locked_at = now(), locked_by = :w, attempts = attempts + 1
                     WHERE job_id = (SELECT job_id FROM job WHERE status = 'queued' AND run_after <= now()
                                     ORDER BY run_after, job_id FOR UPDATE SKIP LOCKED LIMIT 1)
                     RETURNING *""", w=worker)


def complete(db: DB, job_id: str, result: dict) -> None:
    db.exec("UPDATE job SET status = 'succeeded', finished_at = now(), result = CAST(:r AS jsonb), locked_by = NULL WHERE job_id = :j",
            r=json.dumps(result, default=str), j=job_id)


def defer(db: DB, job_id: str, until: datetime) -> None:
    """Re-queue without counting an attempt (used for politeness rate limits)."""
    db.exec("UPDATE job SET status = 'queued', run_after = :u, attempts = greatest(attempts - 1, 0), locked_by = NULL WHERE job_id = :j",
            u=until, j=job_id)


def fail(db: DB, job: dict, error: str) -> str:
    if job["attempts"] >= job["max_attempts"]:
        db.exec("UPDATE job SET status = 'dead', last_error = :e, finished_at = now(), locked_by = NULL WHERE job_id = :j",
                e=error[:2000], j=job["job_id"])
        notify(db, "source_failure", f"Job failed permanently: {job['job_type']}", f"dead:{job['job_id']}", "admin", "critical",
               error[:1000], "job", job["job_id"])
        return "dead"
    delay = BASE_BACKOFF_SECONDS * (2 ** (job["attempts"] - 1))
    db.exec("UPDATE job SET status = 'queued', last_error = :e, run_after = :ra, locked_by = NULL WHERE job_id = :j",
            e=error[:2000], ra=datetime.now(timezone.utc) + timedelta(seconds=delay), j=job["job_id"])
    return "retry"


def schedule_due(db: DB, now: datetime | None = None) -> int:
    """Enqueue one source_check per active source per cadence slot, and hourly sweeps. Idempotent per slot."""
    now = now or datetime.now(timezone.utc)
    epoch = int(now.timestamp())
    n = 0
    for s in db.all("SELECT source_id, cadence_minutes FROM source WHERE active AND approved_at IS NOT NULL AND cadence_minutes IS NOT NULL"):
        slot = epoch // (s["cadence_minutes"] * 60)
        n += bool(enqueue(db, "source_check", {"source_id": s["source_id"]}, f"source_check:{s['source_id']}:{slot}"))
    n += bool(enqueue(db, "sweeps", {}, f"sweeps:{now.strftime('%Y-%m-%dT%H')}"))
    return n


def wait_seconds(start: float, tick: float) -> float:
    return max(0.0, tick - (time.monotonic() - start))
