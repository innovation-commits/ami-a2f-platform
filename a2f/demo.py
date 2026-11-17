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
