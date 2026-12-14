"""Record editor (PRD FR-02): create/edit, re-verification on material change, rule versions, inactive funders."""
import pytest

from a2f.db import system_session
from a2f.governance import editor, workflow as wf
from a2f.matching.service import load_bundles


class F(dict):
    """Minimal stand-in for a submitted form (supports getlist)."""
    def getlist(self, k):
        v = self.get(k, [])
        return v if isinstance(v, list) else [v]


INST = F(display_name="Editor Test Bank", institution_type="commercial_bank", hq_country="KE", aliases="ETB, Editor TB")
PROD = F(name="Editor SME Loan", instrument_class="debt", instrument_type="term_loan", access_route="direct", countries=["KE"],
         purposes=["working_capital"], sectors=["general"], ticket_min="100,000", ticket_max="5000000", ticket_currency="kes")


def _create(as_role):
    with as_role("analyst") as db:
        iid = editor.save_record(db, "institution", None, editor.parse_form("institution", INST), "New funder from research")
        pid = editor.save_record(db, "product", None, editor.parse_form("product", PROD), "Added from funder site",
                                 parent={"institution_id": iid})
    return iid, pid


def test_create_records_as_drafts_with_history(clean_db, as_role):
    iid, pid = _create(as_role)
    with system_session(owner=True) as db:
        i = db.one("SELECT * FROM institution WHERE institution_id = :i", i=iid)
        p = db.one("SELECT * FROM finance_product WHERE product_id = :p", p=pid)
        assert i["aliases"] == ["ETB", "Editor TB"] and i["verification_status"] == "needs_verification"
        assert float(p["ticket_min"]) == 100000 and p["ticket_currency"] == "KES" and p["publication_state"] == "draft"
        assert db.scalar("SELECT count(*) FROM review_event WHERE action IN ('institution.create','product.create')") == 2


def test_material_edit_on_published_record_needs_reverification(clean_db, as_role):
    iid, pid = _create(as_role)
    with as_role("reviewer") as db:
        wf.verify_record(db, "product", pid, "https://official.invalid/loan", "Official page excerpt here", availability="rolling")
    with as_role("publisher") as db:
        wf.publish_record(db, "product", pid, "verified")
    # non-material edit: stays published
    with as_role("analyst") as db:
        editor.save_record(db, "product", pid, editor.parse_form("product", F(PROD, summary="Short summary")), "Added summary")
        assert db.scalar("SELECT publication_state FROM finance_product WHERE product_id = :p", p=pid) == "published"
    # material edit: back to review, out of the approved feed
    with as_role("analyst") as db:
        editor.save_record(db, "product", pid, editor.parse_form("product", F(PROD, summary="Short summary", ticket_max="9000000")), "Max raised per funder")
        r = db.one("SELECT verification_status, publication_state, availability_status, version FROM finance_product WHERE product_id = :p", p=pid)
    assert r["verification_status"] == "needs_verification" and r["publication_state"] == "in_review" and r["availability_status"] == "rolling"
    with as_role("external_viewer") as db:
        assert db.scalar("SELECT count(*) FROM finance_product") == 0
    with system_session(owner=True) as db:
        ev = db.one("SELECT before_state, after_state, rationale FROM review_event WHERE action = 'product.edit.material'")
        assert ev["before_state"] == {"ticket_max": 5000000.0} and ev["after_state"] == {"ticket_max": 9000000.0}


def test_rule_new_version_supersedes_old(clean_db, as_role):
    _, pid = _create(as_role)
    with as_role("analyst") as db:
        r1 = editor.add_rule(db, pid, {"attribute": "years_operating", "operator": "gte", "value": "2", "criterion_text": "Two years trading"}, "From site")
        r2 = editor.add_rule(db, pid, {"attribute": "years_operating", "operator": "gte", "value": "3", "criterion_text": "Three years trading"}, "Site updated", supersedes=r1)
        rows = {r["rule_id"]: r for r in db.all("SELECT rule_id, review_state, rule_version, value FROM eligibility_rule")}
    assert rows[r1]["review_state"] == "superseded" and rows[r2]["review_state"] == "draft" and rows[r2]["rule_version"] == 2
    with as_role("analyst") as db, pytest.raises(wf.WorkflowError):
        editor.add_rule(db, pid, {"attribute": "founder_age", "operator": "between", "value": "18", "criterion_text": "Youth 18-35"}, "x")


def test_inactive_funder_excluded_from_matching_and_search(clean_db, as_role):
    iid, pid = _create(as_role)
    with as_role("analyst") as db:
        assert len(load_bundles(db, scope="include_unverified")) == 1
    with as_role("analyst") as db, pytest.raises(wf.Forbidden):
        editor.set_institution_activity(db, iid, False, "stopped lending")
    with as_role("publisher") as db:
        editor.set_institution_activity(db, iid, False, "Stopped SME lending in 2026")
    with as_role("analyst") as db:
        assert load_bundles(db, scope="include_unverified") == []
        from a2f.web.routes_catalogue import explorer_query
        assert explorer_query(db, {}) == [] and len(explorer_query(db, {"include_inactive": "1"})) == 1


def test_advisor_cannot_edit(clean_db, as_role):
    with as_role("advisor") as db, pytest.raises(wf.Forbidden):
        editor.save_record(db, "institution", None, editor.parse_form("institution", INST), "trying")


def test_change_log_page_and_downloads(clean_db, as_role):
    import io
    import openpyxl
    from fastapi.testclient import TestClient
    from a2f.web.app import create_app
    from tests.conftest import LEGACY
    from a2f.importers.workbooks import import_workbook
    with system_session(owner=True) as db:
        import_workbook(db, LEGACY / "Uganda_FSP_1_Banks_product_features_2025-11-26.xls")
    iid, pid = _create(as_role)
    with as_role("analyst") as db:
        editor.save_record(db, "product", pid, editor.parse_form("product", F(PROD, ticket_max="7000000")), "Max raised after call with bank")
    c = TestClient(create_app(), follow_redirects=False)
    c.post("/login", data={"email": "analyst@demo.a2f.local", "password": "test-demo-password-123"})
    page = c.get("/changes").text
    assert "Max raised after call with bank" in page and "ticket max: 5,000,000 → 7,000,000" in page
    assert "Workbook imported" in page
    x = c.get("/changes.xlsx")
    assert x.status_code == 200
    ws = openpyxl.load_workbook(io.BytesIO(x.content))["Change log"]
    assert ws["A1"].value == "When (UTC)" and ws.max_row >= 4
    assert "text/csv" in c.get("/changes.csv?etype=product").headers["content-type"]
    ext = TestClient(create_app(), follow_redirects=False)
    ext.post("/login", data={"email": "external-viewer@demo.a2f.local", "password": "test-demo-password-123"})
    assert ext.get("/changes").status_code == 403 and ext.get("/changes.xlsx").status_code == 403
