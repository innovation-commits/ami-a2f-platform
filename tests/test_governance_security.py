"""Permission, row-level security, four-eyes and audit tests (PRD §15 scenario 8, acceptance checklist)."""
import pytest
from sqlalchemy.exc import ProgrammingError, DBAPIError

from a2f.db import system_session
from a2f.governance import workflow as wf


def _seed_product(as_role, published=False, demo=False):
    with as_role("analyst") as db:
        iid = db.scalar("INSERT INTO institution(display_name, institution_type) VALUES ('Sec Test Bank', 'commercial_bank') RETURNING institution_id")
        pid = db.scalar("""INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type, is_demo)
                           VALUES (:i, 'Sec Test Loan', 'debt', 'term_loan', :d) RETURNING product_id""", i=iid, d=demo)
        db.exec("INSERT INTO product_coverage(product_id, country_iso2) VALUES (:p, 'KE')", p=pid)
        rid = db.scalar("""INSERT INTO eligibility_rule(product_id, attribute, operator, value, rule_kind, basis, criterion_text)
                           VALUES (:p, 'years_operating', 'gte', '2', 'hard', 'published', 'Two years') RETURNING rule_id""", p=pid)
    if published:
        with as_role("reviewer") as db:
            wf.verify_record(db, "product", pid, "https://official.invalid/p", "Official page states the terms", availability="rolling")
        with as_role("publisher") as db:
            wf.publish_record(db, "product", pid, "Verified")
    return iid, pid, rid


def _sme(as_role, role="advisor", user=None, label="SME A"):
    with as_role(role, user) as db:
        return db.scalar("""INSERT INTO sme_profile(label, created_by, consent_obtained, consent_recorded_at, consent_text_version,
                               attributes, retention_until)
                            VALUES (:l, :u, true, now(), 'v1', '{"country":"KE"}', current_date + 365) RETURNING sme_profile_id""",
                         l=label, u=db.user_id)


def test_role_permissions_enforced_in_workflow(clean_db, as_role):
    _, pid, rid = _seed_product(as_role)
    with as_role("analyst") as db, pytest.raises(wf.Forbidden):
        wf.verify_record(db, "product", pid, "https://x.invalid", "some excerpt text")
    with as_role("advisor") as db, pytest.raises(wf.Forbidden):
        wf.publish_record(db, "product", pid, "nope")
    with as_role("reviewer") as db, pytest.raises(wf.Forbidden):
        wf.publish_record(db, "product", pid, "reviewers cannot publish")
    with as_role("publisher") as db, pytest.raises(wf.WorkflowError):
        wf.publish_record(db, "product", pid, "not verified yet")
    with as_role("publisher") as db, pytest.raises(wf.WorkflowError):
        wf.approve_rule(db, rid, "product not verified")


def test_verification_requires_primary_evidence(clean_db, as_role):
    _, pid, _ = _seed_product(as_role)
    with as_role("reviewer") as db, pytest.raises(wf.WorkflowError):
        wf.verify_record(db, "product", pid, "https://aggregator.invalid", "Listed on an aggregator", source_type="aggregator")
    with as_role("reviewer") as db, pytest.raises(wf.WorkflowError):
        wf.verify_record(db, "product", pid, "", "")


def test_four_eyes_on_publish(clean_db, as_role, users):
    _, pid, _ = _seed_product(as_role)
    with as_role("admin") as db:
        db.exec("INSERT INTO app_user(email, display_name, role, password_hash) VALUES ('dual@x.invalid', 'Dual', 'publisher', 'x')")
        dual = db.scalar("SELECT user_id FROM app_user WHERE email = 'dual@x.invalid'")
    with as_role("reviewer") as db:
        wf.verify_record(db, "product", pid, "https://official.invalid", "Official terms excerpt")
    with system_session(owner=True) as db:   # simulate the same person verifying, then publishing
        db.exec("UPDATE finance_product SET verified_by = :u WHERE product_id = :p", u=dual, p=pid)
    with as_role("publisher", dual) as db, pytest.raises(wf.Forbidden):
        wf.publish_record(db, "product", pid, "self-approval")


def test_database_blocks_publishing_unverified_and_open_without_verification(clean_db, as_role):
    _, pid, _ = _seed_product(as_role)
    with pytest.raises(DBAPIError):
        with as_role("admin") as db:
            db.exec("UPDATE finance_product SET publication_state = 'published' WHERE product_id = :p", p=pid)
    with pytest.raises(DBAPIError):
        with as_role("admin") as db:
            db.exec("UPDATE finance_product SET availability_status = 'open' WHERE product_id = :p", p=pid)


def test_external_viewer_sees_only_published_non_demo(clean_db, as_role):
    _seed_product(as_role, published=False)
    _, pub, _ = _seed_product(as_role, published=True)
    _seed_product(as_role, published=True, demo=True)
    with as_role("external_viewer") as db:
        ids = [r["product_id"] for r in db.all("SELECT product_id FROM finance_product")]
        assert ids == [pub]
        assert db.scalar("SELECT count(*) FROM discovery_candidate") == 0
        assert db.scalar("SELECT count(*) FROM sme_profile") == 0
    with as_role("analyst") as db:
        assert db.scalar("SELECT count(*) FROM finance_product") == 3


def test_sme_profiles_private_to_creating_advisor(clean_db, as_role):
    with as_role("admin") as db:
        db.exec("INSERT INTO app_user(email, display_name, role, password_hash) VALUES ('adv2@x.invalid', 'Advisor 2', 'advisor', 'x')")
        adv2 = db.scalar("SELECT user_id FROM app_user WHERE email = 'adv2@x.invalid'")
    mine = _sme(as_role)
    _sme(as_role, "advisor", adv2, "SME B")
    with as_role("advisor") as db:
        assert [r["sme_profile_id"] for r in db.all("SELECT sme_profile_id FROM sme_profile")] == [mine]
    for role in ("analyst", "reviewer", "publisher", "external_viewer"):
        with as_role(role) as db:
            assert db.scalar("SELECT count(*) FROM sme_profile") == 0
    with as_role("admin") as db:
        assert db.scalar("SELECT count(*) FROM sme_profile") == 2


def test_sme_profile_requires_consent(clean_db, as_role):
    with pytest.raises(DBAPIError):
        with as_role("advisor") as db:
            db.exec("""INSERT INTO sme_profile(label, created_by, consent_obtained, consent_recorded_at, consent_text_version, retention_until)
                       VALUES ('x', :u, false, now(), 'v1', current_date)""", u=db.user_id)


def test_runtime_role_cannot_delete_records_or_rewrite_audit(clean_db, as_role):
    _seed_product(as_role)
    with pytest.raises((ProgrammingError, DBAPIError)):
        with as_role("admin") as db:
            db.exec("DELETE FROM institution")
    with pytest.raises((ProgrammingError, DBAPIError)):
        with as_role("admin") as db:
            db.exec("UPDATE audit_log SET action = 'tampered'")


def test_actions_are_audited(clean_db, as_role):
    _, pid, rid = _seed_product(as_role, published=True)
    with as_role("publisher") as db:
        wf.approve_rule(db, rid, "Matches official page")
    with system_session(owner=True) as db:
        actions = [r["action"] for r in db.all("SELECT action FROM audit_log ORDER BY at")]
    assert {"product.verify", "product.publish", "rule.approve"} <= set(actions)


def test_closed_record_kept_and_searchable(clean_db, as_role):
    _, pid, _ = _seed_product(as_role, published=True)
    with as_role("publisher") as db:
        wf.set_publication_state(db, "product", pid, "retired", "Product withdrawn by lender")
    with as_role("analyst") as db:
        r = db.one("SELECT publication_state FROM finance_product WHERE product_id = :p", p=pid)
    assert r["publication_state"] == "retired"


def test_taxonomy_enforced_by_database(clean_db, as_role):
    with pytest.raises(DBAPIError):
        with as_role("analyst") as db:
            db.exec("INSERT INTO institution(display_name, institution_type) VALUES ('Bad', 'not_a_type')")
