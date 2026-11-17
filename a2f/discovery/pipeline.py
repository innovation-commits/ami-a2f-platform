"""Discovery pipeline: source -> permitted fetch -> snapshot -> parse -> normalise -> dedupe/diff -> review queue.

Nothing in this module changes a published record. New items and detected changes become discovery
candidates for human review (PRD §8.2). Re-running on unchanged content creates nothing (idempotent).
"""
from __future__ import annotations

import difflib
import hashlib
import json
from datetime import datetime, timezone

from a2f.db import DB
from a2f.discovery.connectors import CONNECTORS, ParserError
from a2f.discovery.fetcher import (HttpFetcher, PermanentFetchError, RateLimited, RobotsDisallowed,
                                   TransientFetchError, check_robots, reserve_slot)
from a2f.governance.notify import notify

FAILURES_BEFORE_REVIEW = 3
CHANGE_FIELDS = {"title": "name", "closes_at": "closes_at", "opens_at": "opens_at", "official_url": "official_url",
                 "status_hint": "application_status"}


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def _norm(s: str | None) -> str:
    return " ".join((s or "").lower().split())


def run_source(db: DB, source_id: str, fetcher: HttpFetcher | None = None, force: bool = False, job_id: str | None = None) -> dict:
    src = db.one("SELECT * FROM source WHERE source_id = :s", s=source_id)
    if not src:
        return {"status": "missing_source"}
    if not src["approved_at"]:
        return {"status": "skipped", "reason": "source not approved by an admin"}
    if not src["active"] and not force:
        return {"status": "skipped", "reason": "source inactive"}
    connector = CONNECTORS.get(src["connector_type"])
    if not connector:
        return {"status": "skipped", "reason": f"no connector for type {src['connector_type']}"}
    fetcher = fetcher or HttpFetcher()
    run_id = db.scalar("INSERT INTO crawl_run(source_id, job_id) VALUES (:s, :j) RETURNING run_id", s=source_id, j=job_id)
    try:
        check_robots(db, fetcher, src["url"])
        reserve_slot(db, src["url"], src["min_interval_seconds"])
        res = fetcher.get(src["url"])
    except RateLimited:
        db.exec("UPDATE crawl_run SET status = 'failed', finished_at = now(), error = 'rate limited; requeued' WHERE run_id = :r", r=run_id)
        raise
    except RobotsDisallowed as e:
        return _fail(db, src, run_id, "blocked", str(e), "blocked")
    except PermanentFetchError as e:
        return _fail(db, src, run_id, "failed", str(e), "blocked" if e.kind == "blocked" else "failing", e.status)
    except TransientFetchError as e:
        out = _fail(db, src, run_id, "failed", str(e), "degraded")
        out["retry"] = True          # recorded and committed; the worker schedules a backoff retry
        return out

    checksum = hashlib.sha256(res.text.encode()).hexdigest()
    db.exec("""INSERT INTO snapshot(source_id, url, http_status, content_type, checksum, content)
               VALUES (:s, :u, :h, :c, :k, :t) ON CONFLICT (url, checksum) DO NOTHING""",
            s=source_id, u=res.url, h=res.status, c=res.content_type, k=checksum, t=res.text[:500_000])
    snap = db.scalar("SELECT snapshot_id FROM snapshot WHERE url = :u AND checksum = :k", u=res.url, k=checksum)

    if checksum == src["last_checksum"] and not force:
        db.exec("UPDATE crawl_run SET status = 'no_change', finished_at = now(), http_status = :h, snapshot_id = :sn WHERE run_id = :r",
                h=res.status, sn=snap, r=run_id)
        _healthy(db, src, checksum)
        _touch_checked(db, src)
        return {"status": "no_change", "run_id": run_id}

    try:
        items = connector.parse(res.text, res.url, src["parser_config"] or {})
    except ParserError as e:
        return _fail(db, src, run_id, "parser_drift", str(e), "parser_drift", res.status, snap)
    min_items = int((src["parser_config"] or {}).get("min_items", 1))
    if len(items) < min_items:
        return _fail(db, src, run_id, "parser_drift",
                     f"expected at least {min_items} item(s), parsed {len(items)}; page layout may have changed",
                     "parser_drift", res.status, snap)

    created = changes = 0
    for item in items:
        n = item.normalised()
        c, ch = _queue_item(db, src, run_id, snap, n, item.confidence())
        created += c
        changes += ch
    db.exec("""UPDATE crawl_run SET status = 'succeeded', finished_at = now(), http_status = :h, items_found = :i,
               candidates_created = :c, changes_detected = :ch, snapshot_id = :sn WHERE run_id = :r""",
            h=res.status, i=len(items), c=created, ch=changes, sn=snap, r=run_id)
    _healthy(db, src, checksum)
    _touch_checked(db, src)
    return {"status": "succeeded", "run_id": run_id, "items": len(items), "candidates_created": created, "changes": changes}


def _queue_item(db: DB, src: dict, run_id: str, snap: str, n: dict, confidence: str) -> tuple[int, int]:
    match, score = _match_call(db, src, n)
    dedupe_key = f"{src['source_id']}|{(n.get('url') or '').rstrip('/').lower()}|{_norm(n.get('title'))}"
    content_hash = _hash({k: v for k, v in n.items() if k not in ("published_text",)})[:24]
    extracted = {**n, "institution_id": src.get("institution_id"), "source_name": src["name"]}
    if match:
        diff = {}
        for f, col in CHANGE_FIELDS.items():
            new = n.get(f) if f != "official_url" else n.get("url")
            if new in (None, "", "unknown"):
                continue
            old = match.get(col)
            old_s = old.isoformat() if hasattr(old, "isoformat") else old
            if f == "title" and _norm(new) == _norm(old_s):
                continue
            if f == "official_url" and (old_s or "").rstrip("/") == str(new).rstrip("/"):
                continue
            if str(old_s) != str(new):
                diff[col] = {"before": old_s, "after": new}
        if _amount_changed(db, match, n):
            p = db.one("SELECT ticket_min, ticket_max, ticket_currency FROM finance_product WHERE product_id = :p", p=match["product_id"])
            diff["ticket_terms"] = {"before": f"{p['ticket_min']}–{p['ticket_max']} {p['ticket_currency']}",
                                    "after": f"{n.get('amount_min')}–{n.get('amount_max')} {n.get('currency')}"}
        if not diff:
            return 0, 0
        kind, entity_type, matched = "change", "call", match["call_id"]
    else:
        diff, kind, entity_type, matched = {}, "new", "call", None
    inserted = db.scalar(
        """INSERT INTO discovery_candidate(source_id, run_id, snapshot_id, origin, kind, entity_type, matched_entity_id, match_score,
               candidate_url, extracted, proposed_changes, extraction_confidence, dedupe_key, content_hash, status)
           VALUES (:s, :r, :sn, 'crawler', :k, :et, :m, :ms, :u, CAST(:x AS jsonb), CAST(:d AS jsonb), :c, :dk, :h, 'discovered')
           ON CONFLICT (dedupe_key, content_hash) DO NOTHING RETURNING candidate_id""",
        s=src["source_id"], r=run_id, sn=snap, k=kind, et=entity_type, m=matched, ms=score, u=n.get("url"),
        x=json.dumps(extracted, default=str), d=json.dumps(diff, default=str), c=confidence, dk=dedupe_key, h=content_hash)
    if not inserted:
        return 0, 0
    if kind == "change":
        notify(db, "change_detected", f"Change detected: {n.get('title')}", f"cand:{inserted}", "reviewer", "warning",
               f"Fields changed: {', '.join(diff)}", "candidate", inserted)
    else:
        notify(db, "new_candidate", f"New discovery: {n.get('title')}", f"cand:{inserted}", "analyst", "info",
               None, "candidate", inserted)
    return 1, 1 if kind == "change" else 0


def _amount_changed(db: DB, call: dict, n: dict) -> bool:
    if not call.get("product_id"):
        return False
    p = db.one("SELECT ticket_min, ticket_max, ticket_currency FROM finance_product WHERE product_id = :p", p=call["product_id"])
    if not p:
        return False
    return any(n.get(a) is not None and (p[b] is None or float(n[a]) != float(p[b]))
               for a, b in (("amount_min", "ticket_min"), ("amount_max", "ticket_max"))) or \
        (n.get("currency") and n["currency"] != p["ticket_currency"])


def _match_call(db: DB, src: dict, n: dict) -> tuple[dict | None, float | None]:
    url = (n.get("url") or "").rstrip("/")
    if url and url != src["url"].rstrip("/"):
        m = db.one("SELECT * FROM opportunity_call WHERE rtrim(official_url, '/') = :u AND publication_state <> 'retired' LIMIT 1", u=url)
        if m:
            return m, 1.0
    if src.get("institution_id") and n.get("title"):
        best, best_s = None, 0.0
        for c in db.all("SELECT * FROM opportunity_call WHERE institution_id = :i AND publication_state <> 'retired'", i=src["institution_id"]):
            s = difflib.SequenceMatcher(None, _norm(c["name"]), _norm(n["title"])).ratio()
            if s > best_s:
                best, best_s = c, s
        if best and best_s >= 0.85:
            return best, round(best_s, 3)
    return None, None


def _healthy(db: DB, src: dict, checksum: str) -> None:
    db.exec("""UPDATE source SET health = 'healthy', last_run_at = now(), last_success_at = now(), consecutive_failures = 0,
               last_error = NULL, last_checksum = :k WHERE source_id = :s""", k=checksum, s=src["source_id"])


def _touch_checked(db: DB, src: dict) -> None:
    """Record that linked records were *checked* (fetched) — this is not verification."""
    if src.get("institution_id"):
        db.exec("UPDATE opportunity_call SET last_checked_at = now() WHERE institution_id = :i", i=src["institution_id"])


def _fail(db: DB, src: dict, run_id: str, run_status: str, error: str, health: str, http_status: int | None = None,
          snap: str | None = None) -> dict:
    db.exec("UPDATE crawl_run SET status = :st, finished_at = now(), error = :e, http_status = :h, snapshot_id = :sn WHERE run_id = :r",
            st=run_status, e=error[:2000], h=http_status, sn=snap, r=run_id)
    fails = db.scalar("""UPDATE source SET health = :h, last_run_at = now(), consecutive_failures = consecutive_failures + 1,
                         last_error = :e WHERE source_id = :s RETURNING consecutive_failures""", h=health, e=error[:2000], s=src["source_id"])
    kind = "parser_drift" if health == "parser_drift" else "source_failure"
    day = datetime.now(timezone.utc).date().isoformat()
    notify(db, kind, f"Source {health.replace('_', ' ')}: {src['name']}", f"{kind}:{src['source_id']}:{day}", "analyst",
           "critical" if fails >= FAILURES_BEFORE_REVIEW else "warning", error, "source", src["source_id"])
    if fails >= FAILURES_BEFORE_REVIEW:
        key = f"source_issue:{src['source_id']}"
        db.exec("""INSERT INTO discovery_candidate(source_id, run_id, origin, kind, entity_type, matched_entity_id, candidate_url, extracted,
                       dedupe_key, content_hash, status, reviewer_note)
                   VALUES (:s, :r, 'crawler', 'source_issue', 'institution', :i, :u, CAST(:x AS jsonb), :k, :h, 'needs_verification', :n)
                   ON CONFLICT DO NOTHING""",
                s=src["source_id"], r=run_id, i=src.get("institution_id"), u=src["url"],
                x=json.dumps({"error": error, "consecutive_failures": fails, "health": health}),
                k=key, h=day, n="Repeated source failure. An unreachable page is NOT evidence that an opportunity closed: "
                                "check the official site manually and decide.")
    return {"status": run_status, "run_id": run_id, "error": error, "consecutive_failures": fails}
