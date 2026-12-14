"""Fictional demo catalogue so the demo can show every match outcome.

Every record here is is_demo = true, named "DEMO …", and excluded from exports, external views and the
recommendation feed by the database view v_published_product and row-level security.
These are NOT real funders.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from a2f.db import DB

DEMO_NOTE = "FICTIONAL DEMO RECORD. Not a real funder. Exists only to demonstrate platform behaviour."


def _user(db: DB, role: str) -> str | None:
    return db.scalar("SELECT user_id FROM app_user WHERE role = :r AND is_demo ORDER BY user_id LIMIT 1", r=role)


def seed_demo_catalogue(db: DB, today: date | None = None) -> dict:
    today = today or date.today()
    if db.scalar("SELECT count(*) FROM institution WHERE is_demo"):
        return {"skipped": "demo catalogue already present"}
    reviewer = _user(db, "reviewer")
    publisher = _user(db, "publisher")
    vt = f"{today.isoformat()}T09:00:00+00:00"

    def inst(name, itype, countries):
        iid = db.scalar("""INSERT INTO institution(display_name, institution_type, hq_country, description, verification_status,
                               publication_state, last_checked_at, last_verified_at, verified_by, is_demo)
                           VALUES (:n, :t, :c, :d, 'verified', 'published', :v, :v, :r, true) RETURNING institution_id""",
                        n=name, t=itype, c=countries[0], d=DEMO_NOTE, v=vt, r=reviewer)
        for c in countries:
            db.exec("INSERT INTO institution_coverage(institution_id, country_iso2) VALUES (:i, :c)", i=iid, c=c)
        return iid

    def prod(iid, name, ic, it, countries, tmin, tmax, cur, avail, purposes, stages, tg=(), sectors=("general",), route="direct"):
        pid = db.scalar(
            """INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type, access_route, purposes, sectors,
                   stages, target_groups, ticket_min, ticket_max, ticket_currency, application_route, application_url,
                   official_source_url, summary, availability_status, verification_status, publication_state,
                   last_checked_at, last_verified_at, verified_by, is_demo, evidence_strength)
               VALUES (:i, :n, :ic, :it, :route, :pur, :sec, :stg, :tg, :mn, :mx, :cur, 'Apply through the demo portal',
                   'https://demo.invalid/apply', 'https://demo.invalid/terms', :d, :av, 'verified', 'published', :v, :v, :r, true,
                   'published_exact') RETURNING product_id""",
            i=iid, n=name, ic=ic, it=it, route=route, pur=list(purposes), sec=list(sectors), stg=list(stages), tg=list(tg),
            mn=tmin, mx=tmax, cur=cur, d=DEMO_NOTE, av=avail, v=vt, r=reviewer)
        for c in countries:
            db.exec("INSERT INTO product_coverage(product_id, country_iso2) VALUES (:p, :c)", p=pid, c=c)
        evd = db.scalar("""INSERT INTO evidence(entity_type, entity_id, source_type, url_or_file, excerpt, observed_at, confidence,
                               review_state, verified_by, verified_at)
                           VALUES ('product', :p, 'official_page', 'https://demo.invalid/terms', :x, :v, 'high', 'accepted', :r, :v)
                           RETURNING evidence_id""", p=pid, x=DEMO_NOTE, v=vt, r=reviewer)
        db.exec("""INSERT INTO published_version(entity_type, entity_id, version, payload, published_by, rationale)
                   VALUES ('product', :p, 1, CAST(:pl AS jsonb), :u, 'Demo seed')""",
                p=pid, pl=json.dumps({"name": name, "demo": True}), u=publisher or "system")
        return pid, evd

    def rule(pid, evd, attr, op, val, text, currency=None, applies_if=None):
        db.exec("""INSERT INTO eligibility_rule(product_id, attribute, operator, value, currency, applies_if, rule_kind, basis,
                       review_state, criterion_text, evidence_id, approved_by, approved_at)
                   VALUES (:p, :a, :o, CAST(:v AS jsonb), :c, CAST(:ai AS jsonb), 'hard', 'published', 'approved', :t, :e, :u, :at)""",
                p=pid, a=attr, o=op, v=json.dumps(val), c=currency, ai=json.dumps(applies_if) if applies_if else None,
                t=text, e=evd, u=publisher, at=vt)

    def doc(pid, code, stage="application", mandatory=True, basis="published"):
        db.exec("""INSERT INTO document_requirement(product_id, document_code, stage, requirement_basis, mandatory, review_state)
                   VALUES (:p, :c, :s, :b, :m, 'approved')""", p=pid, c=code, s=stage, b=basis, m=mandatory)

    out = {}
    a = inst("DEMO Mwangaza Bank", "commercial_bank", ["KE"])
    p, e = prod(a, "DEMO SME Growth Loan", "debt", "term_loan", ["KE"], 500000, 5000000, "KES", "rolling",
                ["working_capital", "growth_expansion"], ["operating_small", "growth"])
    rule(p, e, "years_operating", "gte", 2, "Operating for at least 2 years")
    rule(p, e, "legal_form", "not_in", ["unregistered"], "Registered business")
    rule(p, e, "credit_ok", "is_true", None, "No unresolved loan default")
    doc(p, "business_registration_cert"); doc(p, "bank_statements_6m"); doc(p, "id_government")
    doc(p, "audited_financials_2y", "due_diligence", False, "common_due_diligence")
    out["growth_loan"] = p

    p, e = prod(a, "DEMO Secured Asset Loan", "debt", "asset_finance", ["KE"], 1000000, 20000000, "KES", "rolling",
                ["asset_purchase"], ["growth", "established_medium"])
    rule(p, e, "collateral_available", "is_true", None, "Collateral covering the loan is mandatory")
    rule(p, e, "years_operating", "gte", 1, "Operating for at least 1 year")
    doc(p, "collateral_documents"); doc(p, "supplier_quotations")
    out["asset_loan"] = p

    b = inst("DEMO Imara Women's Fund", "foundation_grantmaker", ["KE"])
    p, e = prod(b, "DEMO Women-Led Matching Grant", "grant", "matching_grant", ["KE"], 1000000, 10000000, "KES", "open",
                ["growth_expansion"], ["operating_small", "growth"], tg=("women",), route="programme_cohort")
    rule(p, e, "women_owned_or_led", "is_true", None, "Women-owned or women-led")
    rule(p, e, "matching_funds", "is_true", None, "Applicant can match 50% of the grant")
    doc(p, "budget_use_of_funds"); doc(p, "matching_funds_evidence"); doc(p, "business_registration_cert")
    db.exec("""INSERT INTO opportunity_call(product_id, institution_id, name, opens_at, closes_at, official_url, application_status,
                   verification_status, publication_state, last_checked_at, last_verified_at, verified_by, is_demo)
               VALUES (:p, :i, 'DEMO Matching Grant Round 3', :o, :c, 'https://demo.invalid/round3', 'open', 'verified', 'published',
                       :v, :v, :r, true)""",
            p=p, i=b, o=today - timedelta(days=10), c=today + timedelta(days=20), v=vt, r=reviewer)
    out["women_grant"] = p

    c = inst("DEMO Shamba Agri Finance", "mfi_non_deposit", ["KE"])
    p, e = prod(c, "DEMO Seasonal Input Finance", "debt", "input_finance", ["KE"], 50000, 1000000, "KES", "closed",
                ["agricultural_inputs"], ["operating_small"], sectors=("agriculture_agribusiness",))
    rule(p, e, "sector", "in", ["agriculture_agribusiness"], "Agricultural enterprise")
    db.exec("""INSERT INTO opportunity_call(product_id, institution_id, name, opens_at, closes_at, official_url, application_status,
                   verification_status, publication_state, last_checked_at, last_verified_at, verified_by, is_demo)
               VALUES (:p, :i, 'DEMO Long-rains season window', :o, :c, 'https://demo.invalid/season', 'closed', 'verified', 'published',
                       :v, :v, :r, true)""",
            p=p, i=c, o=today - timedelta(days=120), c=today - timedelta(days=30), v=vt, r=reviewer)
    out["input_finance_closed"] = p

    d = inst("DEMO Pearl Uganda Fund", "private_credit_fund", ["UG"])
    p, e = prod(d, "DEMO Uganda SME Loan", "debt", "term_loan", ["UG"], 10000000, 200000000, "UGX", "rolling",
                ["working_capital"], ["growth"])
    rule(p, e, "years_operating", "gte", 1, "Operating for at least 1 year")
    out["uganda_loan"] = p

    out["fixture_institution"] = inst("DEMO Fixture Fund (fictional crawler test site)", "foundation_grantmaker", ["KE"])

    pg = db.scalar("""INSERT INTO programme(name, description, filter_spec, active) VALUES ('DEMO Women in Growth (programme view)',
                     'Demo programme view: a saved audience over the master catalogue, not a copy of it.',
                     CAST(:f AS jsonb), true) RETURNING programme_id""",
                   f=json.dumps({"countries": ["KE"], "target_groups": ["women"], "include_demo": True}))
    out["programme"] = pg
    db.audit("demo.seed_catalogue", detail=out)
    return out


def purge_demo(db: DB) -> dict:
    """Remove every fictional DEMO record and demo user (owner role; used when switching to production).

    Real records are never deleted by the platform; this touches only rows flagged is_demo, rows that belong to
    them, and data created by demo users. History stays in audit_log.
    """
    q = lambda sql, **kw: [r["id"] for r in db.all(sql, **kw)]  # noqa: E731
    ins = q("SELECT institution_id AS id FROM institution WHERE is_demo")
    prd = q("SELECT product_id AS id FROM finance_product WHERE is_demo OR institution_id = ANY(:i)", i=ins)
    cal = q("SELECT call_id AS id FROM opportunity_call WHERE is_demo OR institution_id = ANY(:i) OR product_id = ANY(:p)", i=ins, p=prd)
    usr = q("SELECT user_id AS id FROM app_user WHERE is_demo")
    sme = q("SELECT sme_profile_id AS id FROM sme_profile WHERE is_demo OR created_by = ANY(:u)", u=usr)
    mrn = q("SELECT match_run_id AS id FROM match_run WHERE sme_profile_id = ANY(:s)", s=sme)
    src = q("SELECT source_id AS id FROM source WHERE institution_id = ANY(:i)", i=ins)
    cnd = q("""SELECT candidate_id AS id FROM discovery_candidate WHERE source_id = ANY(:s)
               OR matched_entity_id = ANY(:e) OR applied_entity_id = ANY(:e)""", s=src, e=ins + cal + prd)
    rul = q("SELECT rule_id AS id FROM eligibility_rule WHERE product_id = ANY(:p) OR call_id = ANY(:c)", p=prd, c=cal)
    doc = q("SELECT requirement_id AS id FROM document_requirement WHERE product_id = ANY(:p) OR call_id = ANY(:c)", p=prd, c=cal)
    ents = ins + prd + cal + rul + doc
    n = {}

    def d(table, where, **kw):
        n[table] = n.get(table, 0) + db.exec(f"DELETE FROM {table} WHERE {where}", **kw)

    d("shortlist_override", "match_run_id = ANY(:m)", m=mrn)
    d("match_run", "match_run_id = ANY(:m)", m=mrn)
    d("sme_profile", "sme_profile_id = ANY(:s)", s=sme)
    d("review_event", "candidate_id = ANY(:c) OR entity_id = ANY(:e)", c=cnd, e=ents)
    d("discovery_candidate", "candidate_id = ANY(:c)", c=cnd)
    d("eligibility_rule", "rule_id = ANY(:r)", r=rul)
    d("document_requirement", "requirement_id = ANY(:r)", r=doc)
    d("evidence", "entity_id = ANY(:e) OR source_id = ANY(:s)", e=ents + cnd, s=src)
    d("crawl_run", "source_id = ANY(:s)", s=src)
    d("snapshot", "source_id = ANY(:s)", s=src)
    d("source", "source_id = ANY(:s)", s=src)
    d("opportunity_call", "call_id = ANY(:c)", c=cal)
    d("programme_product", "product_id = ANY(:p)", p=prd)
    d("product_coverage", "product_id = ANY(:p)", p=prd)
    d("finance_product", "product_id = ANY(:p)", p=prd)
    d("institution_coverage", "institution_id = ANY(:i)", i=ins)
    d("institution", "institution_id = ANY(:i)", i=ins)
    d("published_version", "entity_id = ANY(:e)", e=ents)
    d("notification", "entity_id = ANY(:e)", e=ents + cnd + src)
    d("programme", "name LIKE 'DEMO %'")
    for table, col in (("institution", "verified_by"), ("finance_product", "verified_by"), ("opportunity_call", "verified_by"),
                       ("evidence", "verified_by"), ("eligibility_rule", "approved_by"), ("source", "approved_by"),
                       ("source", "owner_user_id"), ("discovery_candidate", "assigned_to"), ("api_key", "created_by")):
        db.exec(f"UPDATE {table} SET {col} = NULL WHERE {col} = ANY(:u)", u=usr)
    d("app_user", "user_id = ANY(:u)", u=usr)
    db.audit("demo.purge", detail={k: v for k, v in n.items() if v})
    return {k: v for k, v in n.items() if v}
