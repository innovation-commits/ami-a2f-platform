"""Uganda FSP field-mapping workbooks (.xls, providers in columns)."""
from a2f.db import system_session
from a2f.importers.workbooks import import_workbook
from tests.conftest import LEGACY

FEAT = LEGACY / "Uganda_FSP_1_Banks_product_features_2025-11-26.xls"
REQ = LEGACY / "Uganda_FSP_2_Loan_requirements_2025-11-27.xls"


def q(sql, **kw):
    with system_session(owner=True) as db:
        return db.all(sql, **kw)


def test_uganda_import_counts_lineage_and_status(clean_db):
    with system_session(owner=True) as db:
        f = import_workbook(db, FEAT)
        r = import_workbook(db, REQ)
        again = import_workbook(db, FEAT)
    assert f["institutions"] == 20 and f["products"] == 26 and r["providers"] == 19 and again["skipped"]
    assert q("SELECT count(*) AS n FROM institution WHERE hq_country = 'UG'")[0]["n"] == 20
    # one institution with several products (Equity split into 5, no collapse)
    assert q("""SELECT count(*) AS n FROM finance_product p JOIN institution i USING (institution_id)
                WHERE i.display_name = 'Equity Bank Uganda'""")[0]["n"] == 5
    # nothing verified or open; currency kept
    st = q("SELECT count(*) FILTER (WHERE verification_status <> 'needs_verification' OR availability_status <> 'unknown') AS bad FROM finance_product")[0]
    assert st["bad"] == 0
    assert q("SELECT ticket_currency FROM finance_product WHERE name = 'SME / working capital loan'")[0]["ticket_currency"] == "USD"
    # local SACCOs restricted to their districts; national banks not restricted
    loc = {r["name"]: r["location_tags"] for r in q("""SELECT i.display_name AS name, pc.location_tags FROM product_coverage pc
               JOIN finance_product p USING (product_id) JOIN institution i USING (institution_id) WHERE i.hq_country = 'UG'""")}
    assert loc["Doho Farmers' SACCO"] == ["UG-BUTALEJA"] and loc["Stanbic Bank Uganda"] == []
    # unrelated 'Internal' sheet excluded in both files; every provider column has a disposition
    assert q("SELECT count(*) AS n FROM import_ledger WHERE sheet_name = 'Internal' AND disposition = 'excluded'")[0]["n"] == 2
    assert q("SELECT count(*) AS n FROM import_ledger WHERE record_kind = 'provider_column'")[0]["n"] == 20
    assert q("SELECT count(*) AS n FROM import_ledger WHERE disposition IN ('failed','needs_review')")[0]["n"] == 0
    # requirements stored as evidence (Sebei SACCO is not in the requirements file)
    assert q("SELECT count(*) AS n FROM evidence WHERE field_name = 'loan_requirements'")[0]["n"] == 25
    assert "Centinary Bank" in q("SELECT aliases FROM institution WHERE display_name = 'Centenary Bank'")[0]["aliases"]


def test_requirements_without_features_need_review(clean_db):
    with system_session(owner=True) as db:
        r = import_workbook(db, REQ)
    assert r["providers"] == 0
    assert q("SELECT count(*) AS n FROM import_ledger WHERE disposition = 'needs_review'")[0]["n"] == 19
