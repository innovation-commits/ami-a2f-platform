"""Public landing page, signed-in directory home, and removal of DEMO data for production."""
import re

from fastapi.testclient import TestClient

from a2f.db import system_session
from a2f.demo import purge_demo, seed_demo_catalogue
from a2f.importers.workbooks import import_workbook
from tests.conftest import LEGACY


def _import():
    with system_session(owner=True) as db:
        import_workbook(db, LEGACY / "Kenya_SME_Funder_Directory_2026.xlsm")


def test_landing_shows_aggregates_only_and_home_needs_login(clean_db):
    _import()
    from a2f.web.app import create_app
    c = TestClient(create_app(), follow_redirects=False)
    r = c.get("/")
    assert r.status_code == 200
    assert "Finance providers" in r.text and ">20<" in r.text          # 20 Kenya institutions (all in directory), as a count
    assert "Ota Growth loan" not in r.text and "HEVA" not in r.text    # no record-level data for anonymous visitors
    r = c.get("/explore?q=women")
    assert r.status_code == 303 and "next=%2Fexplore%3Fq%3Dwomen" in r.headers["location"]


def test_signed_in_home_lists_funders(clean_db):
    _import()
    from a2f.web.app import create_app
    c = TestClient(create_app(), follow_redirects=False)
    c.post("/login", data={"email": "advisor@demo.a2f.local", "password": "test-demo-password-123"})
    r = c.get("/")
    assert r.status_code == 200 and "Find finance that fits" in r.text
    assert re.search(r"HEVA Fund|Kenya Industrial Estates|Uwezo Fund", r.text)
    assert c.get("/dashboard").status_code == 200


def test_purge_demo_removes_only_demo(clean_db, as_role):
    _import()
    with system_session(owner=True) as db:
        seed_demo_catalogue(db)
        real_before = db.scalar("SELECT count(*) FROM finance_product WHERE NOT is_demo")
    with as_role("advisor") as db:
        db.exec("""INSERT INTO sme_profile(label, created_by, consent_obtained, consent_recorded_at, consent_text_version, retention_until)
                   VALUES ('t', :u, true, now(), 'v1', current_date + 1)""", u=db.user_id)
    with system_session(owner=True) as db:
        out = purge_demo(db)
        assert out["institution"] == 5 and out["app_user"] == 6
        assert db.scalar("SELECT count(*) FROM finance_product WHERE is_demo") == 0
        assert db.scalar("SELECT count(*) FROM institution WHERE is_demo") == 0
        assert db.scalar("SELECT count(*) FROM app_user") == 0
        assert db.scalar("SELECT count(*) FROM sme_profile") == 0
        assert db.scalar("SELECT count(*) FROM finance_product") == real_before
        assert db.scalar("SELECT count(*) FROM audit_log WHERE action = 'demo.purge'") == 1
