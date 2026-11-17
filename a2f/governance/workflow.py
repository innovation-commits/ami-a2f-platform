"""Editorial workflow: discovery candidates and catalogue records move through review before publication.

Candidate states: discovered -> triaged -> needs_verification -> verified -> approved (applied + published)
                  any -> rejected | duplicate
Rules enforced here AND by database constraints:
  * Only reviewers verify; only publishers approve/publish (admins can do both).
  * Four-eyes: the person who verified a candidate cannot also approve it (unless admin).
  * Verification requires evidence (official URL + excerpt). Aggregator/search-lead evidence cannot verify.
  * Publishing writes a published_version snapshot, an audit entry and review_event, and flags affected match runs stale.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from a2f.auth import can
from a2f.db import DB
from a2f.governance.notify import notify
from a2f.matching.service import flag_stale_runs

PRIMARY_EVIDENCE = ("official_page", "official_document", "term_sheet", "application_form", "direct_communication")


class WorkflowError(Exception):
    pass


class Forbidden(WorkflowError):
    pass


def _need(db: DB, cap: str) -> None:
    if not can(db.role, cap):
        raise Forbidden(f"role '{db.role}' cannot {cap}")


def _event(db: DB, action: str, rationale: str | None = None, candidate_id: str | None = None, entity_type: str | None = None,
           entity_id: str | None = None, before: dict | None = None, after: dict | None = None) -> None:
    db.exec("""INSERT INTO review_event(candidate_id, entity_type, entity_id, actor, actor_role, action, rationale, before_state, after_state)
               VALUES (:c, :et, :eid, :a, :r, :act, :why, CAST(:b AS jsonb), CAST(:af AS jsonb))""",
            c=candidate_id, et=entity_type, eid=entity_id, a=db.user_id, r=db.role, act=action, why=rationale,
            b=json.dumps(before, default=str) if before is not None else None,
            af=json.dumps(after, default=str) if after is not None else None)
    db.audit(action, entity_type or "candidate", entity_id or candidate_id, {"rationale": rationale})


def _candidate(db: DB, cid: str) -> dict:
    c = db.one("SELECT * FROM discovery_candidate WHERE candidate_id = :c FOR UPDATE", c=cid)
    if not c:
        raise WorkflowError("candidate not found")
    return c


# ---------------------------------------------------------------- candidate actions
def triage(db: DB, cid: str, note: str | None = None, assign_to: str | None = None) -> None:
    _need(db, "discovery.triage")
    c = _candidate(db, cid)
    if c["status"] not in ("discovered", "triaged"):
        raise WorkflowError(f"cannot triage from {c['status']}")
    db.exec("UPDATE discovery_candidate SET status = 'triaged', assigned_to = coalesce(:a, assigned_to), reviewer_note = coalesce(:n, reviewer_note) WHERE candidate_id = :c",
            a=assign_to, n=note, c=cid)
    _event(db, "candidate.triage", note, cid)


def edit(db: DB, cid: str, fields: dict, note: str | None = None) -> None:
    _need(db, "discovery.triage")
    c = _candidate(db, cid)
    if c["status"] in ("approved", "rejected", "duplicate"):
        raise WorkflowError("candidate is closed")
    new = {**c["extracted"], **{k: v for k, v in fields.items() if v not in (None, "")}}
    status = "needs_verification" if c["status"] == "verified" else c["status"]   # edits after verification need re-verification
    db.exec("UPDATE discovery_candidate SET extracted = CAST(:x AS jsonb), status = :s WHERE candidate_id = :c",
            x=json.dumps(new, default=str), s=status, c=cid)
    _event(db, "candidate.edit", note, cid, before=c["extracted"], after=new)


def request_verification(db: DB, cid: str, note: str | None = None) -> None:
    _need(db, "discovery.triage")
    c = _candidate(db, cid)
    if c["status"] not in ("discovered", "triaged"):
        raise WorkflowError(f"cannot request verification from {c['status']}")
    db.exec("UPDATE discovery_candidate SET status = 'needs_verification' WHERE candidate_id = :c", c=cid)
    notify(db, "review_due", f"Verification requested: {c['extracted'].get('title') or c['extracted'].get('display_name')}",
           f"verify:{cid}", "reviewer", "info", note, "candidate", cid)
    _event(db, "candidate.request_verification", note, cid)


def verify(db: DB, cid: str, evidence_url: str, excerpt: str, source_type: str = "official_page", note: str | None = None) -> str:
    _need(db, "discovery.verify")
    if source_type not in PRIMARY_EVIDENCE:
        raise WorkflowError("verification needs primary evidence (official page, document, term sheet, form or direct communication)")
    if not evidence_url or not excerpt or len(excerpt.strip()) < 10:
        raise WorkflowError("verification needs the official URL and the exact excerpt relied on")
    c = _candidate(db, cid)
    if c["status"] not in ("triaged", "needs_verification", "discovered"):
        raise WorkflowError(f"cannot verify from {c['status']}")
    now = datetime.now(timezone.utc)
    evd = db.scalar("""INSERT INTO evidence(entity_type, entity_id, source_type, source_id, url_or_file, snapshot_id, excerpt, observed_at,
                           confidence, review_state, verified_by, verified_at, created_by)
                       VALUES ('call', :cid, :st, :sid, :u, :sn, :x, :o, 'high', 'accepted', :v, :o, :v) RETURNING evidence_id""",
                    cid=cid, st=source_type, sid=c["source_id"], u=evidence_url, sn=c["snapshot_id"], x=excerpt, o=now, v=db.user_id)
    db.exec("""UPDATE discovery_candidate SET status = 'verified', reviewer_note = coalesce(:n, reviewer_note),
               extracted = extracted || CAST(:x AS jsonb) WHERE candidate_id = :c""",
            n=note, c=cid, x=json.dumps({"_verified_by": db.user_id, "_verified_at": now.isoformat(), "_evidence_id": evd}))
    _event(db, "candidate.verify", note, cid, after={"evidence_id": evd})
    return evd


def reject(db: DB, cid: str, reason: str, duplicate_of: str | None = None) -> None:
    _need(db, "discovery.triage")
    if not reason or len(reason.strip()) < 5:
        raise WorkflowError("a rejection reason is required")
    c = _candidate(db, cid)
    if c["status"] in ("approved",):
        raise WorkflowError("approved candidates cannot be rejected; supersede the published record instead")
    status = "duplicate" if duplicate_of else "rejected"
    db.exec("UPDATE discovery_candidate SET status = :s, reviewer_note = :r, matched_entity_id = coalesce(:d, matched_entity_id) WHERE candidate_id = :c",
            s=status, r=reason, d=duplicate_of, c=cid)
    _event(db, f"candidate.{status}", reason, cid)


def approve(db: DB, cid: str, rationale: str, institution_id: str | None = None, product_id: str | None = None) -> str:
    """Apply a verified candidate to the catalogue and publish it. Returns the affected entity id."""
    _need(db, "discovery.approve")
    c = _candidate(db, cid)
    if c["status"] != "verified":
        raise WorkflowError("only verified candidates can be approved")
    x = c["extracted"]
    if db.role != "admin" and x.get("_verified_by") == db.user_id:
        raise Forbidden("four-eyes rule: the verifier cannot also approve")
    if not rationale or len(rationale.strip()) < 5:
        raise WorkflowError("an approval rationale is required")
    verified_at, verified_by, evd = x.get("_verified_at"), x.get("_verified_by"), x.get("_evidence_id")

    if c["kind"] in ("new",) and c["entity_type"] == "call":
        inst = institution_id or x.get("institution_id")
        if not inst:
            raise WorkflowError("choose the institution this call belongs to")
        status = x.get("status_hint") if x.get("status_hint") in ("open", "upcoming", "closed") else "unknown"
        entity = db.scalar("""INSERT INTO opportunity_call(product_id, institution_id, name, opens_at, closes_at, official_url, application_status,
                                  verification_status, publication_state, last_checked_at, last_verified_at, verified_by, restrictions_note, is_demo)
                              VALUES (:p, :i, :n, :o, :cl, :u, :s, 'verified', 'published', now(), :va, :vb, :r,
                                      (SELECT is_demo FROM institution WHERE institution_id = :i)) RETURNING call_id""",
                           p=product_id, i=inst, n=x.get("title"), o=x.get("opens_at"), cl=x.get("closes_at"), u=x.get("url"),
                           s=status, va=verified_at, vb=verified_by, r=x.get("eligibility_text"))
        etype = "call"
    elif c["kind"] in ("change", "expiry") and c["entity_type"] == "call":
        entity, etype = c["matched_entity_id"], "call"
        before = db.one("SELECT * FROM opportunity_call WHERE call_id = :c FOR UPDATE", c=entity)
        changes = c["proposed_changes"] or {}
        sets, params = [], {"c": entity}
        for col in ("name", "opens_at", "closes_at", "official_url", "application_status"):
            if col in changes:
                sets.append(f"{col} = :{col}")
                val = changes[col]["after"]
                params[col] = val if col != "application_status" or val in ("open", "upcoming", "closed", "presumed_expired", "rolling", "unknown") else "unknown"
        if c["kind"] == "expiry":
            sets.append("application_status = 'closed'")
        sets += ["verification_status = 'verified'", "publication_state = 'published'", "last_verified_at = :va",
                 "verified_by = :vb", "last_checked_at = now()", "version = version + 1"]
        params.update(va=verified_at, vb=verified_by)
        db.exec(f"UPDATE opportunity_call SET {', '.join(sets)} WHERE call_id = :c", **params)
        if "ticket_terms" in changes and before.get("product_id"):
            notify(db, "change_detected", f"Ticket terms observed changed for {before['name']}: update the product record",
                   f"terms:{cid}", "reviewer", "warning", json.dumps(changes["ticket_terms"]), "product", before["product_id"])
        if before.get("product_id"):
            flag_stale_runs(db, before["product_id"], f"Call {entity} changed via {cid}")
    elif c["kind"] == "new" and c["entity_type"] == "institution":
        entity = db.scalar("""INSERT INTO institution(display_name, institution_type, homepage_url, hq_country, verification_status, publication_state,
                                  last_checked_at, last_verified_at, verified_by, description)
                              VALUES (:n, :t, :h, :c, 'verified', 'published', now(), :va, :vb, :d) RETURNING institution_id""",
                           n=x.get("display_name"), t=x.get("institution_type", "other"), h=x.get("homepage_url") or x.get("url"),
                           c=x.get("country"), va=verified_at, vb=verified_by, d=x.get("context"))
        if x.get("country"):
            db.exec("INSERT INTO institution_coverage(institution_id, country_iso2) VALUES (:i, :c) ON CONFLICT DO NOTHING", i=entity, c=x["country"])
        etype = "institution"
    elif c["kind"] == "source_issue":
        entity, etype = c["source_id"], "source"
        db.exec("UPDATE source SET active = false WHERE source_id = :s", s=entity)
    else:
        raise WorkflowError(f"approval for {c['kind']}/{c['entity_type']} must be completed in the record editor")

    if evd and etype in ("call", "institution"):
        db.exec("UPDATE evidence SET entity_type = :et, entity_id = :eid WHERE evidence_id = :e", et=etype, eid=entity, e=evd)
    if etype in ("call", "institution"):
        _publish_version(db, etype, entity, rationale)
    db.exec("UPDATE discovery_candidate SET status = 'approved', applied_entity_id = :e WHERE candidate_id = :c", e=entity, c=cid)
    _event(db, "candidate.approve", rationale, cid, etype, entity, after=c["proposed_changes"] or x)
    notify(db, "published", f"Published: {x.get('title') or x.get('display_name') or entity}", f"pub:{cid}", "advisor", "info",
           rationale, etype, entity)
    return entity


# ---------------------------------------------------------------- record-level actions (imported / edited records)
TABLES = {"institution": ("institution", "institution_id"), "product": ("finance_product", "product_id"),
          "call": ("opportunity_call", "call_id")}


def verify_record(db: DB, etype: str, eid: str, evidence_url: str, excerpt: str, source_type: str = "official_page",
                  availability: str | None = None, note: str | None = None) -> str:
    """Reviewer confirms a record against a primary source. Optionally sets current availability."""
    _need(db, "catalogue.verify")
    if source_type not in PRIMARY_EVIDENCE:
        raise WorkflowError("verification needs primary evidence")
    if not evidence_url or not excerpt or len(excerpt.strip()) < 10:
        raise WorkflowError("verification needs the official URL and the exact excerpt relied on")
    table, key = TABLES[etype]
    before = db.one(f"SELECT * FROM {table} WHERE {key} = :i FOR UPDATE", i=eid)
    if not before:
        raise WorkflowError("record not found")
    now = datetime.now(timezone.utc)
    evd = db.scalar("""INSERT INTO evidence(entity_type, entity_id, source_type, url_or_file, excerpt, observed_at, confidence, review_state,
                           verified_by, verified_at, created_by)
                       VALUES (:et, :eid, :st, :u, :x, :o, 'high', 'accepted', :v, :o, :v) RETURNING evidence_id""",
                    et=etype, eid=eid, st=source_type, u=evidence_url, x=excerpt, o=now, v=db.user_id)
    sets = "verification_status = 'verified', last_verified_at = :o, last_checked_at = :o, verified_by = :v"
    params = dict(o=now, v=db.user_id, i=eid)
    col = {"product": "availability_status", "call": "application_status"}.get(etype)
    if availability and col:
        sets += f", {col} = :a"
        params["a"] = availability
    db.exec(f"UPDATE {table} SET {sets} WHERE {key} = :i", **params)
    _event(db, f"{etype}.verify", note, entity_type=etype, entity_id=eid, before={"verification_status": before["verification_status"]},
           after={"verification_status": "verified", "availability": availability, "evidence_id": evd})
    if etype == "product":
        flag_stale_runs(db, eid, "Product re-verified")
    return evd


def publish_record(db: DB, etype: str, eid: str, rationale: str) -> None:
    _need(db, "catalogue.publish")
    table, key = TABLES[etype]
    rec = db.one(f"SELECT * FROM {table} WHERE {key} = :i FOR UPDATE", i=eid)
    if not rec:
        raise WorkflowError("record not found")
    if rec["verification_status"] != "verified":
        raise WorkflowError("only verified records can be published")
    if db.role != "admin" and rec.get("verified_by") == db.user_id:
        raise Forbidden("four-eyes rule: the verifier cannot also publish")
    db.exec(f"UPDATE {table} SET publication_state = 'published', version = version + 1 WHERE {key} = :i", i=eid)
    _publish_version(db, etype, eid, rationale)
    _event(db, f"{etype}.publish", rationale, entity_type=etype, entity_id=eid)
    if etype == "product":
        flag_stale_runs(db, eid, "Product published / republished")


def set_publication_state(db: DB, etype: str, eid: str, state: str, rationale: str) -> None:
    """Suspend, retire or supersede. Records are never deleted."""
    _need(db, "catalogue.publish")
    if state not in ("suspended", "retired", "superseded", "draft"):
        raise WorkflowError("invalid state")
    table, key = TABLES[etype]
    db.exec(f"UPDATE {table} SET publication_state = :s, version = version + 1 WHERE {key} = :i", s=state, i=eid)
    _event(db, f"{etype}.{state}", rationale, entity_type=etype, entity_id=eid)
    if etype == "product":
        flag_stale_runs(db, eid, f"Product {state}")


def approve_rule(db: DB, rule_id: str, rationale: str, basis: str | None = None) -> None:
    """Publisher approves an eligibility rule. Only approved + published-basis hard rules can exclude an SME."""
    _need(db, "rules.approve")
    r = db.one("SELECT r.*, p.verification_status FROM eligibility_rule r LEFT JOIN finance_product p ON p.product_id = r.product_id WHERE rule_id = :r", r=rule_id)
    if not r:
        raise WorkflowError("rule not found")
    if r["verification_status"] != "verified":
        raise WorkflowError("verify the product against a current official source before approving its rules")
    new_basis = basis or r["basis"]
    db.exec("""UPDATE eligibility_rule SET review_state = 'approved', basis = :b, approved_by = :u, approved_at = now(),
               rule_version = rule_version + CASE WHEN review_state = 'approved' THEN 1 ELSE 0 END WHERE rule_id = :r""",
            b=new_basis, u=db.user_id, r=rule_id)
    _event(db, "rule.approve", rationale, entity_type="rule", entity_id=rule_id, before={"review_state": r["review_state"], "basis": r["basis"]},
           after={"review_state": "approved", "basis": new_basis})
    flag_stale_runs(db, r["product_id"], f"Rule {rule_id} approved")


def reject_rule(db: DB, rule_id: str, rationale: str) -> None:
    _need(db, "rules.approve")
    db.exec("UPDATE eligibility_rule SET review_state = 'rejected' WHERE rule_id = :r", r=rule_id)
    _event(db, "rule.reject", rationale, entity_type="rule", entity_id=rule_id)


def _publish_version(db: DB, etype: str, eid: str, rationale: str) -> None:
    table, key = TABLES[etype]
    rec = db.one(f"SELECT * FROM {table} WHERE {key} = :i", i=eid)
    for k in ("contact_internal",):
        rec.pop(k, None)
    v = db.scalar("SELECT coalesce(max(version), 0) + 1 FROM published_version WHERE entity_type = :t AND entity_id = :i", t=etype, i=eid)
    db.exec("""INSERT INTO published_version(entity_type, entity_id, version, payload, published_by, rationale)
               VALUES (:t, :i, :v, CAST(:p AS jsonb), :u, :r)""",
            t=etype, i=eid, v=v, p=json.dumps(rec, default=str), u=db.user_id, r=rationale)
