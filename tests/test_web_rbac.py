"""HTTP-level permission tests: the server, not just the UI, refuses actions outside a role."""
import re

import pytest
from fastapi.testclient import TestClient

PW = "test-demo-password-123"


@pytest.fixture()
def client_for(clean_db):
    from a2f.web.app import create_app
    app = create_app()

    def _login(role):
        c = TestClient(app, follow_redirects=False)
        r = c.post("/login", data={"email": f"{role.replace('_', '-')}@demo.a2f.local", "password": PW})
        assert r.status_code == 303
        page = c.get("/explore").text
        c.csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        return c
    return _login


@pytest.fixture()
def product(as_role):
    with as_role("analyst") as db:
        iid = db.scalar("INSERT INTO institution(display_name, institution_type) VALUES ('Web Test', 'commercial_bank') RETURNING institution_id")
        return db.scalar("INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type) VALUES (:i, 'Web Loan', 'debt', 'term_loan') RETURNING product_id", i=iid)


def test_login_required(clean_db):
    from a2f.web.app import create_app
    c = TestClient(create_app(), follow_redirects=False)
    assert c.get("/explore").status_code == 303
    assert c.get("/api/v1/products").status_code == 401


def test_wrong_password_rejected(clean_db):
    from a2f.web.app import create_app
    c = TestClient(create_app(), follow_redirects=False)
    c.post("/login", data={"email": "admin@demo.a2f.local", "password": "wrong"})
    assert c.get("/dashboard").status_code == 303


@pytest.mark.parametrize("role", ["analyst", "advisor", "reviewer", "external_viewer"])
def test_non_publishers_cannot_publish(client_for, product, role):
    c = client_for(role)
    r = c.post(f"/records/product/{product}/publish", data={"csrf": c.csrf, "rationale": "trying"})
    assert r.status_code == 403


@pytest.mark.parametrize("role", ["analyst", "advisor", "publisher", "external_viewer"])
def test_non_reviewers_cannot_verify(client_for, product, role):
    c = client_for(role)
    r = c.post(f"/records/product/{product}/verify", data={"csrf": c.csrf, "evidence_url": "https://x.invalid", "excerpt": "official text here"})
    assert r.status_code == 403


def test_csrf_required(client_for, product):
    c = client_for("reviewer")
    r = c.post(f"/records/product/{product}/verify", data={"evidence_url": "https://x.invalid", "excerpt": "official text here"})
    assert r.status_code == 400


def test_external_viewer_cannot_read_internal(client_for, product):
    c = client_for("external_viewer")
    assert c.get(f"/products/{product}").status_code == 404     # unpublished: hidden by row-level security
    assert c.get("/discovery").status_code == 403
    assert c.get("/match").status_code == 403
    assert c.get("/api/v1/candidates").status_code == 403
    assert c.get("/api/v1/products").json()["count"] == 0


def test_reviewer_then_publisher_flow(client_for, product):
    r = client_for("reviewer")
    assert r.post(f"/records/product/{product}/verify", data={"csrf": r.csrf, "evidence_url": "https://official.invalid",
                  "excerpt": "Official page states terms", "availability": "rolling"}).status_code == 303
    p = client_for("publisher")
    assert p.post(f"/records/product/{product}/publish", data={"csrf": p.csrf, "rationale": "verified"}).status_code == 303
    feed = p.get("/api/v1/feed/approved-products").json()
    assert feed["count"] == 1 and feed["items"][0]["product_id"] == product
    ext = client_for("external_viewer")
    assert ext.get(f"/products/{product}").status_code == 200


def test_user_can_change_own_password(client_for):
    c = client_for("advisor")
    bad = c.post("/account/password", data={"csrf": c.csrf, "current": "wrong", "new": "a-new-password-123", "confirm": "a-new-password-123"})
    assert bad.status_code == 303
    ok = c.post("/account/password", data={"csrf": c.csrf, "current": PW, "new": "a-new-password-123", "confirm": "a-new-password-123"})
    assert ok.status_code == 303
    from a2f.web.app import create_app
    c2 = TestClient(create_app(), follow_redirects=False)
    c2.post("/login", data={"email": "advisor@demo.a2f.local", "password": "a-new-password-123"})
    assert c2.get("/dashboard").status_code == 200
