"""Record editor (PRD FR-02): create and edit institutions, products, calls, eligibility rules and document requirements.

Governance rules:
  * Every create/edit writes a review_event with before/after of the changed fields, a rationale and an audit entry.
  * Changing a *material* field (anything that affects eligibility, availability, amounts or where to apply) on a verified
    record sends it back to 'needs_verification'; a published record moves to 'in_review' and leaves external views,
    the approved feed and default matching until a reviewer re-verifies and a publisher republishes it.
  * Approved rules are never edited in place: an edit creates a new draft version and the old one is marked superseded.
  * Nothing is deleted: rules and documents are withdrawn (rejected) with a reason; funders are marked inactive.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from a2f.auth import can
from a2f.db import DB
from a2f.governance.workflow import Forbidden, WorkflowError, _event
from a2f.matching.service import flag_stale_runs

# (field, label, kind, taxonomy_or_options, material)
FIELDS = {
    "institution": [
        ("display_name", "Name", "text", None, True),
        ("legal_name", "Legal name", "text", None, False),
        ("aliases", "Other names (comma separated)", "list", None, False),
        ("institution_type", "Institution type", "enum", "institution_type", True),
        ("hq_country", "Home country (for national funders)", "country", None, False),
        ("geographic_scope", "Geographic scope", "enum", "geographic_scope", False),
        ("homepage_url", "Official website", "url", None, True),
        ("contact_public", "Public contact route", "text", None, False),
        ("contact_internal", "Internal contact (AMI only)", "text", None, False),
        ("description", "Description", "textarea", None, False),
        ("notes", "Internal notes", "textarea", None, False),
    ],
    "product": [
        ("name", "Product name", "text", None, True),
        ("instrument_class", "Instrument class", "enum", "instrument_class", True),
        ("instrument_type", "Instrument type", "enum", "instrument_type", True),
        ("access_route", "Access route", "enum", "access_route", True),
        ("intermediary_note", "Intermediary / partner note", "text", None, False),
        ("countries", "Countries offered", "countries", None, True),
        ("location_tags", "Restricted to locations (leave empty for whole country)", "multi", "location_tag", True),
        ("purposes", "Purposes", "multi", "purpose", True),
        ("sectors", "Sectors", "multi", "sector", True),
        ("stages", "Business stages", "multi", "stage", True),
        ("target_groups", "Target groups", "multi", "target_group", True),
        ("ticket_min", "Minimum amount", "number", None, True),
        ("ticket_max", "Maximum amount", "number", None, True),
        ("ticket_currency", "Currency (ISO code, e.g. KES)", "currency", None, True),
        ("ticket_note", "Amount notes", "textarea", None, False),
        ("pricing_note", "Pricing / interest", "textarea", None, True),
        ("tenor_note", "Tenor / repayment", "textarea", None, False),
        ("security_note", "Security / collateral / match", "textarea", None, True),
        ("application_channels", "Application channels", "multi", "application_channel", False),
        ("application_route", "How to apply", "textarea", None, True),
        ("application_url", "Application URL", "url", None, True),
        ("official_source_url", "Official source URL", "url", None, True),
        ("summary", "Summary", "textarea", None, False),
        ("screening_note", "Screening notes", "textarea", None, False),
    ],
    "call": [
        ("name", "Call / window name", "text", None, True),
        ("product_id", "Product (optional)", "product", None, True),
        ("opens_at", "Opens", "date", None, True),
        ("closes_at", "Closes", "date", None, True),
        ("official_url", "Official call URL", "url", None, True),
        ("window_note", "Window notes", "textarea", None, False),
        ("restrictions_note", "Restrictions", "textarea", None, True),
    ],
}
TABLE = {"institution": ("institution", "institution_id"), "product": ("finance_product", "product_id"),
         "call": ("opportunity_call", "call_id")}
COLUMN_FIELDS = {e: [f[0] for f in specs if f[2] not in ("countries",) and f[0] != "location_tags"] for e, specs in FIELDS.items()}


def _need(db: DB, cap: str) -> None:
    if not can(db.role, cap):
        raise Forbidden(f"role '{db.role}' cannot {cap}")


def _norm(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def parse_form(etype: str, form) -> dict:
    """Turn submitted form values into typed values. `form` supports .get and .getlist."""
    out = {}
    for name, _label, kind, _tax, _m in FIELDS[etype]:
        if kind in ("multi", "countries"):
            out[name] = [v for v in form.getlist(name) if v]
        elif kind == "list":
            out[name] = [x.strip() for x in (form.get(name) or "").split(",") if x.strip()]
        elif kind == "number":
            raw = (form.get(name) or "").replace(",", "").strip()
            if raw:
                try:
                    out[name] = float(raw)
                except ValueError:
                    raise WorkflowError(f"{name} must be a number")
            else:
                out[name] = None
        elif kind == "currency":
            raw = (form.get(name) or "").strip().upper()
            if raw and (len(raw) != 3 or not raw.isalpha()):
                raise WorkflowError("currency must be a 3-letter ISO code")
            out[name] = raw or None
        elif kind == "url":
            raw = (form.get(name) or "").strip()
            if raw and not raw.startswith(("http://", "https://")):
                raise WorkflowError(f"{name} must start with http:// or https://")
            out[name] = raw or None
        else:
            raw = form.get(name)
            out[name] = raw.strip() if isinstance(raw, str) and raw.strip() else None
    return out


def _current(db: DB, etype: str, eid: str) -> dict:
    table, key = TABLE[etype]
    rec = db.one(f"SELECT * FROM {table} WHERE {key} = :i FOR UPDATE", i=eid)
    if not rec:
        raise WorkflowError("record not found")
    if etype == "product":
        cov = db.all("SELECT country_iso2, location_tags FROM product_coverage WHERE product_id = :p ORDER BY country_iso2", p=eid)
        rec["countries"] = [c["country_iso2"] for c in cov]
        rec["location_tags"] = sorted({t for c in cov for t in c["location_tags"]})
    return {k: _norm(v) for k, v in rec.items()}


def save_record(db: DB, etype: str, eid: str | None, values: dict, rationale: str, parent: dict | None = None) -> str:
    """Create (eid None) or update a record. Returns its id."""
    _need(db, "catalogue.edit")
    if not rationale or len(rationale.strip()) < 5:
        raise WorkflowError("say briefly why you are making this change (at least 5 characters)")
    table, key = TABLE[etype]
    cols = [c for c in COLUMN_FIELDS[etype] if c in values]
    if etype == "product":
        if (values.get("ticket_min") is not None or values.get("ticket_max") is not None) and not values.get("ticket_currency"):
            raise WorkflowError("give the currency for the amount range")
        if not values.get("countries"):
            raise WorkflowError("choose at least one country where the product is offered")
    if not values.get("name" if etype != "institution" else "display_name"):
        raise WorkflowError("a name is required")
    if etype == "institution" and not values.get("geographic_scope"):
        values["geographic_scope"] = "national"

    if eid is None:
        params = {c: values[c] for c in cols}
        if etype in ("product", "call"):
            params["institution_id"] = (parent or {}).get("institution_id")
            if not params["institution_id"]:
                raise WorkflowError("choose the institution")
            cols = cols + ["institution_id"]
        col_sql = ", ".join(cols)
        val_sql = ", ".join(f":{c}" for c in cols)
        eid = db.scalar(f"""INSERT INTO {table}({col_sql}, verification_status, publication_state)
                            VALUES ({val_sql}, 'needs_verification', 'draft') RETURNING {key}""", **params)
        before, after = {}, {c: values.get(c) for c in COLUMN_FIELDS[etype] + (["countries", "location_tags"] if etype == "product" else [])}
        action = f"{etype}.create"
    else:
        before = _current(db, etype, eid)
        changed = {f[0] for f in FIELDS[etype] if f[0] in values and _cmp(before.get(f[0])) != _cmp(values.get(f[0]))}
        if not changed:
            raise WorkflowError("nothing changed")
        material = {f[0] for f in FIELDS[etype] if f[4]} & changed
        sets = [f"{c} = :{c}" for c in cols if c in changed]
        params = {c: values[c] for c in cols if c in changed}
        if material and before.get("verification_status") == "verified":
            sets.append("verification_status = 'needs_verification'")
            if before.get("publication_state") == "published":
                sets.append("publication_state = 'in_review'")
            if etype == "call" and ({"opens_at", "closes_at"} & material) and before.get("application_status") in ("open", "upcoming", "rolling"):
                sets.append("application_status = 'unknown'")
            if etype == "product" and before.get("availability_status") in ("open", "upcoming", "rolling") and \
               ({"countries", "location_tags", "application_url"} & material):
                sets.append("availability_status = 'unknown'")
        if sets:
            sets.append("version = version + 1")
            db.exec(f"UPDATE {table} SET {', '.join(sets)} WHERE {key} = :eid", eid=eid, **params)
        after = {c: values.get(c) for c in changed}
        before = {c: before.get(c) for c in changed}
        action = f"{etype}.edit" + (".material" if material else "")
    if etype == "product":
        _save_coverage(db, eid, values.get("countries", []), values.get("location_tags", []))
        flag_stale_runs(db, eid, f"Product edited: {rationale[:80]}")
    _event(db, action, rationale, entity_type=etype, entity_id=eid, before=before, after=after)
    return eid


def _cmp(v):
    if isinstance(v, list):
        return sorted(v)
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _save_coverage(db: DB, pid: str, countries: list[str], tags: list[str]) -> None:
    db.exec("DELETE FROM product_coverage WHERE product_id = :p AND NOT (country_iso2 = ANY(:c))", p=pid, c=countries)
    for c in countries:
        mine = [t for t in tags if t.upper().startswith(f"{c}-")]
        db.exec("""INSERT INTO product_coverage(product_id, country_iso2, location_tags) VALUES (:p, :c, :t)
                   ON CONFLICT (product_id, country_iso2) DO UPDATE SET location_tags = EXCLUDED.location_tags""", p=pid, c=c, t=mine)


# ---------------------------------------------------------------- rules and documents
def parse_rule_value(db: DB, attribute: str, operator: str, raw: str):
    attr = db.one("SELECT data_type FROM sme_attribute WHERE code = :c", c=attribute)
    if not attr:
        raise WorkflowError("unknown attribute")
    raw = (raw or "").strip()
    if operator in ("is_true", "is_false"):
        return None
    numeric = attr["data_type"] in ("number", "money", "percent")
    conv = (lambda x: float(x.replace(",", ""))) if numeric else (lambda x: x)
    try:
        if operator == "between":
            parts = [p for p in raw.replace(" to ", ",").replace("-", ",").split(",") if p.strip()]
            if len(parts) != 2:
                raise WorkflowError("for 'between' give two values, e.g. 18, 35")
            return [conv(parts[0].strip()), conv(parts[1].strip())]
        if operator in ("in", "not_in", "contains_any"):
            vals = [conv(x.strip()) for x in raw.split(",") if x.strip()]
            if not vals:
                raise WorkflowError("give at least one value")
            return vals
        if not raw:
            raise WorkflowError("give a value")
        return conv(raw)
    except ValueError:
        raise WorkflowError("value must be a number for this attribute")


def add_rule(db: DB, product_id: str, form: dict, rationale: str, supersedes: str | None = None) -> str:
    _need(db, "catalogue.edit")
    if not form.get("criterion_text") or len(form["criterion_text"].strip()) < 5:
        raise WorkflowError("write the criterion in plain words (as the funder states it)")
    value = parse_rule_value(db, form["attribute"], form["operator"], form.get("value", ""))
    applies_if = None
    if form.get("if_attribute"):
        applies_if = {"attribute": form["if_attribute"], "operator": form.get("if_operator") or "eq",
                      "value": parse_rule_value(db, form["if_attribute"], form.get("if_operator") or "eq", form.get("if_value", ""))}
    version = 1
    if supersedes:
        version = (db.scalar("SELECT rule_version FROM eligibility_rule WHERE rule_id = :r", r=supersedes) or 0) + 1
    rid = db.scalar("""INSERT INTO eligibility_rule(product_id, attribute, operator, value, currency, applies_if, rule_kind, basis,
                           review_state, criterion_text, source_quote, rule_version, supersedes)
                       VALUES (:p, :a, :o, CAST(:v AS jsonb), :c, CAST(:ai AS jsonb), :k, :b, 'draft', :t, :q, :ver, :sup)
                       RETURNING rule_id""",
                    p=product_id, a=form["attribute"], o=form["operator"], v=json.dumps(value),
                    c=(form.get("currency") or "").upper() or None, ai=json.dumps(applies_if) if applies_if else None,
                    k=form.get("rule_kind") or "hard", b=form.get("basis") or "published", t=form["criterion_text"].strip(),
                    q=(form.get("source_quote") or "").strip() or None, ver=version, sup=supersedes)
    if supersedes:
        db.exec("UPDATE eligibility_rule SET review_state = 'superseded' WHERE rule_id = :r", r=supersedes)
    _event(db, "rule.create" if not supersedes else "rule.new_version", rationale, entity_type="rule", entity_id=rid,
           before={"supersedes": supersedes} if supersedes else None, after={"attribute": form["attribute"], "operator": form["operator"], "value": value})
    flag_stale_runs(db, product_id, "Eligibility rule added or changed")
    return rid


def withdraw_rule(db: DB, rule_id: str, rationale: str) -> str:
    _need(db, "catalogue.edit")
    r = db.one("SELECT product_id, review_state FROM eligibility_rule WHERE rule_id = :r", r=rule_id)
    if not r:
        raise WorkflowError("rule not found")
    db.exec("UPDATE eligibility_rule SET review_state = 'rejected' WHERE rule_id = :r", r=rule_id)
    _event(db, "rule.withdraw", rationale, entity_type="rule", entity_id=rule_id, before={"review_state": r["review_state"]},
           after={"review_state": "rejected"})
    flag_stale_runs(db, r["product_id"], "Eligibility rule withdrawn")
    return r["product_id"]


def add_document(db: DB, product_id: str, code: str, stage: str, basis: str, mandatory: bool, note: str | None, rationale: str) -> str:
    _need(db, "catalogue.edit")
    rid = db.scalar("""INSERT INTO document_requirement(product_id, document_code, stage, requirement_basis, mandatory, note, review_state)
                       VALUES (:p, :c, :s, :b, :m, :n, 'draft')
                       ON CONFLICT ON CONSTRAINT doc_unique DO UPDATE SET requirement_basis = EXCLUDED.requirement_basis,
                         mandatory = EXCLUDED.mandatory, note = EXCLUDED.note, review_state = 'draft'
                       RETURNING requirement_id""", p=product_id, c=code, s=stage, b=basis, m=mandatory, n=note)
    _event(db, "document.set", rationale, entity_type="document_requirement", entity_id=rid,
           after={"document_code": code, "stage": stage, "basis": basis, "mandatory": mandatory})
    flag_stale_runs(db, product_id, "Document requirement changed")
    return rid


def remove_document(db: DB, requirement_id: str, rationale: str) -> str:
    _need(db, "catalogue.edit")
    pid = db.scalar("SELECT product_id FROM document_requirement WHERE requirement_id = :r", r=requirement_id)
    db.exec("UPDATE document_requirement SET review_state = 'rejected' WHERE requirement_id = :r", r=requirement_id)
    _event(db, "document.withdraw", rationale, entity_type="document_requirement", entity_id=requirement_id)
    flag_stale_runs(db, pid, "Document requirement withdrawn")
    return pid


def set_institution_activity(db: DB, iid: str, active: bool, rationale: str) -> None:
    """Mark a funder inactive (stops lending / not engaging) or active again. Inactive funders are kept for history
    but excluded from matching, the approved feed and default search."""
    _need(db, "catalogue.publish")
    if not rationale or len(rationale.strip()) < 5:
        raise WorkflowError("give a reason")
    before = db.scalar("SELECT operating_status FROM institution WHERE institution_id = :i", i=iid)
    new = "active" if active else "inactive"
    db.exec("UPDATE institution SET operating_status = :s, version = version + 1 WHERE institution_id = :i", s=new, i=iid)
    _event(db, f"institution.mark_{new}", rationale, entity_type="institution", entity_id=iid,
           before={"operating_status": before}, after={"operating_status": new})
    for p in db.all("SELECT product_id FROM finance_product WHERE institution_id = :i", i=iid):
        flag_stale_runs(db, p["product_id"], f"Funder marked {new}")
