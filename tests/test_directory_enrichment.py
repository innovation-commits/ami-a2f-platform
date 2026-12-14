"""Funder directory grouped by country / pan-African, and web-research enrichment."""
from fastapi.testclient import TestClient

from a2f.db import system_session
from a2f.importers.workbooks import import_workbook
from a2f.reference.enrichment import apply_enrichment
from tests.conftest import LEGACY


def _load():
    with system_session(owner=True) as db:
        for f in ("A2F Version 0 - Finance Provider+ Products Table Concept.xlsx", "Kenya_SME_Funder_Directory_2026.xlsm",
                  "Uganda_FSP_1_Banks_product_features_2025-11-26.xls"):
            import_workbook(db, LEGACY / f)
        first = apply_enrichment(db)
        second = apply_enrichment(db)
    return first, second


def test_enrichment_idempotent_and_conservative(clean_db):
    first, second = _load()
    assert first["not_found"] == [] and first["updated"] > 30 and second["updated"] == 0
    with system_session(owner=True) as db:
        assert db.scalar("SELECT homepage_url FROM institution WHERE display_name = 'Centenary Bank'") == "https://www.centenarybank.co.ug"
        assert db.scalar("SELECT homepage_url FROM institution WHERE display_name = 'Ballona Ventures'") is None   # no guessed links
        assert db.scalar("SELECT geographic_scope FROM institution WHERE display_name = 'Tony Elumelu Foundation'") == "pan_african"
        # existing website from the workbook is kept; the different search result is noted, not applied
        assert db.scalar("SELECT homepage_url FROM institution WHERE display_name = 'Kenya Industrial Estates'") == "https://kenyaindustrialestates.go.ke"
        assert "kie.co.ke" in db.scalar("SELECT notes FROM institution WHERE display_name = 'Kenya Industrial Estates'")
        assert "Pearl Bank Uganda" in db.scalar("SELECT aliases FROM institution WHERE display_name = 'PostBank Uganda'")
        assert db.scalar("SELECT count(*) FROM evidence WHERE source_type = 'web_search_lead'") > 30
        assert db.scalar("SELECT count(*) FROM review_event WHERE action = 'institution.enrich'") == first["updated"]


def test_directory_grouped_by_country_and_pan_african(clean_db):
    _load()
    from a2f.web.app import create_app
    c = TestClient(create_app(), follow_redirects=False)
    c.post("/login", data={"email": "advisor@demo.a2f.local", "password": "test-demo-password-123"})
    page = c.get("/institutions").text
    assert "Pan-African" in page and ">Kenya <span>" in page and ">Uganda <span>" in page and ">Ghana <span>" in page
    ug = c.get("/institutions?view=UG").text
    assert "Centenary Bank" in ug and "Kenya Industrial Estates" not in ug
    assert "Root Capital" in ug                 # multi-country funder active in Uganda shows under the country view
    assert "HEVA Fund" in ug and "Hustler Fund" not in ug
    multi = c.get("/institutions?view=multi").text
    assert "Tony Elumelu Foundation" in multi and "Centenary Bank" not in multi
