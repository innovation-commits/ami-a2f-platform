"""Legacy migration reconciliation and database-backed matching (PRD §15 scenarios 1, 5, 6, 7, 10)."""
import json

import pytest

from a2f.db import system_session
from a2f.demo import seed_demo_catalogue
from a2f.importers.workbooks import import_workbook
from a2f.matching.service import match_profile
from tests.conftest import LEGACY

KENYA = LEGACY / "Kenya_SME_Funder_Directory_2026.xlsm"
V0 = LEGACY / "A2F Version 0 - Finance Provider+ Products Table Concept.xlsx"


@pytest.fixture()
def imported(clean_db):
    with system_session(owner=True) as db:
        v0 = import_workbook(db, V0)
        ke = import_workbook(db, KENYA)
    return v0, ke


def q(sql, **kw):
    with system_session(owner=True) as db:
        return db.all(sql, **kw)


def test_every_source_row_has_a_disposition(imported):
    # Directory has 24 funder rows; each must appear exactly once in the ledger
    rows = q("SELECT row_ref FROM import_ledger WHERE sheet_name = 'Directory' AND record_kind = 'funder_row'")
    assert sorted(int(r["row_ref"]) for r in rows) == list(range(9, 33))
    assert q("SELECT count(*) AS n FROM import_ledger WHERE sheet_name = 'Document Matrix'")[0]["n"] == 24
    assert q("SELECT count(*) AS n FROM import_ledger WHERE sheet_name = 'Form Extracts'")[0]["n"] == 32
    assert q("SELECT count(*) AS n FROM import_ledger WHERE sheet_name = 'FI Database Structure' AND record_kind = 'fi_row'")[0]["n"] == 6
    assert q("SELECT count(*) AS n FROM import_ledger WHERE disposition = 'failed'")[0]["n"] == 0
    assert all(r["original"] for r in q("SELECT original FROM import_ledger"))


def test_one_institution_many_products_and_splits(imported):
    aecf = q("""SELECT count(*) AS n FROM finance_product p JOIN institution i USING (institution_id)
                WHERE i.display_name LIKE 'AECF%'""")[0]["n"]
    assert aecf == 3
    assert q("SELECT count(*) AS n FROM institution WHERE display_name LIKE 'AECF%'")[0]["n"] == 1
    hustler = q("SELECT count(*) AS n FROM finance_product WHERE name LIKE 'Hustler Fund%'")[0]["n"]
    assert hustler == 3
    assert q("SELECT count(*) AS n FROM import_ledger WHERE sheet_name='Directory' AND disposition='split'")[0]["n"] == 4


def test_nothing_imported_is_verified_open_or_published(imported):
    r = q("""SELECT count(*) FILTER (WHERE verification_status = 'verified') AS v,
                    count(*) FILTER (WHERE availability_status IN ('open','rolling','upcoming')) AS o,
                    count(*) FILTER (WHERE publication_state = 'published') AS p FROM finance_product""")[0]
    assert r == {"v": 0, "o": 0, "p": 0}
    heva = q("SELECT availability_note FROM finance_product WHERE name = 'Ota Growth loan'")[0]
    assert "Open now" in heva["availability_note"] and "NOT VERIFIED" in heva["availability_note"]
    assert q("SELECT count(*) AS n FROM eligibility_rule WHERE review_state <> 'draft'")[0]["n"] == 0


def test_programme_is_not_part_of_product_identity(imported):
    cols = [r["column_name"] for r in q("SELECT column_name FROM information_schema.columns WHERE table_name = 'finance_product'")]
    assert not any("programme" in c or "program" in c for c in cols)
    assert not q("SELECT product_id FROM finance_product WHERE product_id ILIKE '%cap%'")
    assert q("SELECT count(*) AS n FROM programme_product pp JOIN programme g USING (programme_id) WHERE g.name = 'Capplus'")[0]["n"] == 2


def test_v0_duplicate_merged_and_research_tasks_queued(imported):
    assert q("SELECT count(*) AS n FROM institution WHERE display_name = 'Pan African Savings & Loans'")[0]["n"] == 1
    assert q("SELECT disposition FROM import_ledger WHERE sheet_name='FI Database Structure' AND row_ref='15'")[0]["disposition"] == "merged"
    assert q("SELECT count(*) AS n FROM discovery_candidate WHERE dedupe_key LIKE 'v0-product-research:%'")[0]["n"] == 3


def test_reimport_is_noop(imported):
    with system_session(owner=True) as db:
        again = import_workbook(db, KENYA)
    assert again["skipped"] is True
    assert q("SELECT count(*) AS n FROM finance_product")[0]["n"] == 31


def test_legacy_conflicts_logged_for_review(imported):
    rows = q("SELECT row_ref, reason FROM import_ledger WHERE disposition = 'needs_review' AND sheet_name = 'Funder Pathway'")
    assert {r["row_ref"] for r in rows} == {"9", "21", "24"}   # WIDU, Hustler, REACT URL conflicts
    assert all("URL conflict" in r["reason"] for r in rows)


# ---------------- database-backed matching
PROFILE_READY = {"country": "KE", "years_operating": 4, "legal_form": "limited_company", "credit_ok": True,
                 "purpose": "working_capital", "stage": "growth", "funding_amount": {"amount": 2000000, "currency": "KES"},
                 "instruments_acceptable": ["debt", "grant"], "women_owned_or_led": True, "matching_funds": True,
                 "collateral_available": False, "sector": "general"}


def _profile(as_role, attrs, docs):
    with as_role("advisor") as db:
        return db.scalar("""INSERT INTO sme_profile(label, created_by, consent_obtained, consent_recorded_at, consent_text_version,
                               attributes, documents_held, retention_until, is_demo)
                            VALUES ('UAT', :u, true, now(), 'v1', CAST(:a AS jsonb), :d, current_date + 30, true) RETURNING sme_profile_id""",
                         u=db.user_id, a=json.dumps(attrs), d=docs)


def test_db_matching_outcomes_with_demo_catalogue(imported, as_role):
    with system_session(owner=True) as db:
        ids = seed_demo_catalogue(db)
    sme = _profile(as_role, PROFILE_READY, ["business_registration_cert", "bank_statements_6m", "id_government", "budget_use_of_funds"])
    with as_role("advisor") as db:
        out = match_profile(db, sme, scope="published_only")
    by = {r["product_id"]: r for r in out["results"]}
    assert by[ids["growth_loan"]]["outcome"] == "eligible_ready"
    assert by[ids["women_grant"]]["outcome"] == "eligible_docs_missing"          # lacks matching_funds_evidence
    assert by[ids["asset_loan"]]["outcome"] == "ineligible"                       # mandatory collateral
    assert by[ids["input_finance_closed"]]["outcome"] in ("not_currently_open", "ineligible")
    assert ids["uganda_loan"] not in by                                           # filtered by country before evaluation
    assert all(not r["product_name"].startswith(("Ota", "Hustler")) for r in out["results"])   # unverified excluded by default

    with as_role("advisor") as db:
        wide = match_profile(db, sme, scope="include_unverified")
    legacy = [r for r in wide["results"] if not r["is_demo"]]
    assert legacy and all(r["outcome"] in ("pending_verification", "ineligible", "not_currently_open") for r in legacy)
    assert not any(r["outcome"] == "ineligible" and not r["is_demo"] for r in legacy)   # draft rules cannot exclude
    with as_role("analyst") as db:
        assert db.scalar("SELECT count(*) FROM match_run") == 0                   # RLS: analysts cannot see SME match runs
