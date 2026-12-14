"""Background worker: scheduler tick + job execution. Run as its own process: `python -m a2f.cli worker`.

Each phase uses its own transaction so a crash never leaves a half-applied job: claim -> run -> complete/fail.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import time

from a2f.db import system_session
from a2f.discovery.fetcher import RateLimited, TransientFetchError
from a2f.jobs import queue

log = logging.getLogger("a2f.worker")
_stop = False


def _handle(sig, _frame):
    global _stop
    _stop = True


def handle_job(job: dict, fetcher=None) -> dict:
    from a2f.discovery.pipeline import run_source
    from a2f.governance.freshness import run_all_sweeps
    with system_session() as db:
        if job["job_type"] == "source_check":
            return run_source(db, job["payload"]["source_id"], fetcher=fetcher, job_id=job["job_id"])
        if job["job_type"] == "sweeps":
            return run_all_sweeps(db)
    raise ValueError(f"unknown job type {job['job_type']}")


def run_pending(worker_id: str, fetcher=None, limit: int = 50, time_budget_seconds: float | None = None) -> list[dict]:
    done = []
    started = time.monotonic()
    for _ in range(limit):
        if time_budget_seconds is not None and time.monotonic() - started > time_budget_seconds:
            break
        with system_session() as db:
            job = queue.claim(db, worker_id)
        if not job:
            break
        try:
            result = handle_job(job, fetcher)
            if isinstance(result, dict) and result.get("retry"):
                with system_session() as db:
                    state = queue.fail(db, job, result.get("error", "transient failure"))
                done.append({"job_id": job["job_id"], "status": state, "error": result.get("error")})
                continue
            with system_session() as db:
                queue.complete(db, job["job_id"], result)
            done.append({"job_id": job["job_id"], "status": "succeeded", "result": result})
        except RateLimited as e:
            with system_session() as db:
                queue.defer(db, job["job_id"], e.wait_until)
            done.append({"job_id": job["job_id"], "status": "deferred"})
        except (TransientFetchError, Exception) as e:  # noqa: BLE001 - all failures are recorded on the job
            with system_session() as db:
                state = queue.fail(db, job, f"{e.__class__.__name__}: {e}")
            done.append({"job_id": job["job_id"], "status": state, "error": str(e)})
    return done


def run_worker(once: bool = False, tick_seconds: float = 30.0) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    log.info("worker %s started (tick %.0fs)", worker_id, tick_seconds)
    while not _stop:
        start = time.monotonic()
        with system_session() as db:
            n = queue.schedule_due(db)
        if n:
            log.info("scheduled %d job(s)", n)
        for d in run_pending(worker_id):
            log.info("job %s %s", d["job_id"], d["status"])
        if once:
            break
        time.sleep(queue.wait_seconds(start, tick_seconds))
    log.info("worker stopped")
