"""Matching UAT cases (pure engine, no database). Each test states the decision contract it protects."""
from datetime import date

import pytest

from a2f.matching.engine import run_match, evaluate_product

TODAY = date(2026, 11, 17)
PARENTS = {"bank_statements_6m": "grp_bank_statements", "business_registration_cert": "grp_registration"}


def product(**kw):
    p = dict(product_id="PRD-T1", name="Test Loan", instrument_class="debt", instrument_type="term_loan",
             access_route="direct", purposes=["working_capital"], stages=["growth"], target_groups=[],
             ticket_min=100000, ticket_max=1000000, ticket_currency="KES", availability_status="rolling",
             verification_status="verified", last_verified_at="2026-11-10", official_source_url="https://x.invalid",
             application_url="https://x.invalid/apply", application_route="Online", version=1, is_demo=False)
    p.update(kw)
    return p


def rule(attr, op, val=None, rid="RUL-1", kind="hard", basis="published", state="approved", currency=None, applies_if=None):
    return dict(rule_id=rid, attribute=attr, operator=op, value=val, currency=currency, applies_if=applies_if,
                rule_kind=kind, basis=basis, review_state=state, criterion_text=f"{attr} {op} {val}", rule_version=1)


def doc(code, stage="application", mandatory=True, basis="published"):
    return dict(document_code=code, stage=stage, mandatory=mandatory, requirement_basis=basis, label=code)


def bundle(p=None, rules=None, calls=None, docs=None, countries=("KE",), tags=()):
    p = p or product()
    return {"product": p, "institution_name": "Test Inst",
            "coverage": [{"country_iso2": c, "location_tags": list(tags)} for c in countries],
            "rules": rules if rules is not None else [rule("years_operating", "gte", 2)],
            "calls": calls or [], "documents": docs or []}


GOOD = {"country": "KE", "years_operating": 4, "legal_form": "limited_company", "purpose": "working_capital",
        "stage": "growth", "funding_amount": {"amount": 500000, "currency": "KES"}, "collateral_available": True,
        "instruments_acceptable": ["debt", "grant"]}


def one(b, profile=GOOD, docs_held=("bank_statements_6m", "business_registration_cert")):
    return evaluate_product(b, profile, set(docs_held), PARENTS, TODAY)


def test_uat01_eligible_and_ready():
    r = one(bundle(docs=[doc("bank_statements_6m")]))
    assert r.outcome == "eligible_ready"
    assert r.score is not None


def test_uat02_missing_application_document_is_readiness_gap_not_ineligible():
    r = one(bundle(docs=[doc("bank_statements_6m"), doc("tax_compliance_cert")]))
    assert r.outcome == "eligible_docs_missing"
    assert [d["document_code"] for d in r.documents_missing] == ["tax_compliance_cert"]


def test_uat03_missing_audited_accounts_required_only_later_does_not_block():
    """PRD §15: missing audited accounts -> readiness gap, not ineligible, when only a later-stage document."""
    r = one(bundle(docs=[doc("bank_statements_6m"), doc("audited_financials_2y", "due_diligence", False, "common_due_diligence")]))
    assert r.outcome == "eligible_ready"
    assert [d["document_code"] for d in r.documents_later] == ["audited_financials_2y"]


def test_uat04_country_mismatch_excluded_with_reason():
    """PRD §15: Kenya SME vs product not offered in Kenya -> explicit exclusion."""
    r = one(bundle(countries=("UG",)))
    assert r.outcome == "ineligible"
    fail = [c for c in r.checks if c.result == "fail"]
    assert fail[0].check == "gate.country" and fail[0].authoritative


def test_uat05_mandatory_collateral_missing_excluded_with_reason():
    """PRD §15: incompatible mandatory collateral -> explicit exclusion."""
    prof = {**GOOD, "collateral_available": False}
    r = one(bundle(rules=[rule("collateral_available", "is_true")]), prof)
    assert r.outcome == "ineligible"
    assert any(c.attribute == "collateral_available" and c.result == "fail" for c in r.checks)


def test_uat06_unknown_answer_is_never_a_pass():
    prof = {k: v for k, v in GOOD.items() if k != "years_operating"}
    r = one(bundle(), prof)
    assert r.outcome == "pending_verification"
    assert any(c.result == "unknown" and c.reason_type == "profile_gap" for c in r.checks)
    assert any("years_operating" in q for q in r.open_questions)


def test_uat07_unreviewed_rule_cannot_disqualify():
    """Discovery rule: no unreviewed extracted rule becomes a published hard disqualification."""
    prof = {**GOOD, "years_operating": 1}
    r = one(bundle(rules=[rule("years_operating", "gte", 2, state="draft")]), prof)
    assert r.outcome == "pending_verification"
    assert r.checks[-1].result == "fail" and not r.checks[-1].authoritative


def test_uat08_interpreted_rule_cannot_disqualify_even_if_approved():
    prof = {**GOOD, "years_operating": 1}
    r = one(bundle(rules=[rule("years_operating", "gte", 3, basis="interpreted")]), prof)
    assert r.outcome == "pending_verification"


def test_uat09_closed_call_not_currently_open():
    """PRD §15: a closed call stays searchable but is never an open recommendation."""
    p = product(availability_status="unknown")
    calls = [dict(call_id="CAL-1", application_status="closed", closes_at="2026-10-01", last_verified_at="2026-10-02")]
    r = one(bundle(p, calls=calls, docs=[doc("bank_statements_6m")]))
    assert r.outcome == "not_currently_open"


def test_uat10_ineligible_takes_precedence_over_closed():
    p = product(availability_status="closed")
    r = one(bundle(p, countries=("UG",)))
    assert r.outcome == "ineligible" and "Also not currently open" in r.notes


def test_uat11_unverified_product_is_pending_even_when_everything_passes():
    """Imported legacy records (needs_verification) never appear as eligible/ready."""
    p = product(verification_status="needs_verification", availability_status="unknown", last_verified_at=None)
    r = one(bundle(p, docs=[doc("bank_statements_6m")]))
    assert r.outcome == "pending_verification"


def test_uat12_no_rules_means_insufficient_evidence():
    r = one(bundle(rules=[]))
    assert r.outcome == "pending_verification" and r.insufficient_evidence


def test_uat13_currency_mismatch_is_unknown_not_fail():
    prof = {**GOOD, "funding_amount": {"amount": 5000, "currency": "USD"}}
    r = one(bundle(), prof)
    amt = next(c for c in r.checks if c.check == "gate.amount")
    assert amt.result == "unknown" and amt.reason_type == "currency_mismatch"
    assert r.outcome == "pending_verification"


def test_uat14_conditional_rule_only_applies_when_condition_holds():
    """KIE pattern: working-capital applicants need 2 years; asset purchases do not."""
    r_wc = rule("years_operating", "gte", 2, applies_if={"attribute": "purpose", "operator": "eq", "value": "working_capital"})
    young_wc = {**GOOD, "years_operating": 1, "purpose": "working_capital"}
    young_asset = {**GOOD, "years_operating": 1, "purpose": "asset_purchase"}
    assert one(bundle(rules=[r_wc]), young_wc).outcome == "ineligible"
    res = one(bundle(rules=[r_wc], docs=[doc("bank_statements_6m")]), young_asset)
    assert res.checks[-1].result == "not_applicable" and res.outcome == "eligible_ready"


def test_uat15_amount_outside_verified_ticket_range_excluded():
    prof = {**GOOD, "funding_amount": {"amount": 50_000_000, "currency": "KES"}}
    r = one(bundle(), prof)
    assert r.outcome == "ineligible"


def test_uat16_instrument_preference_excludes_debt_for_grant_only_sme():
    prof = {**GOOD, "instruments_acceptable": ["grant"]}
    assert one(bundle(), prof).outcome == "ineligible"


def test_uat17_open_status_without_verification_date_is_not_available():
    calls = [dict(call_id="CAL-2", application_status="open", closes_at="2026-12-30", last_verified_at=None)]
    p = product(availability_status="unknown", last_verified_at="2026-11-10")
    r = one(bundle(p, calls=calls))
    assert r.availability["state"] == "unverified" and r.outcome == "pending_verification"


def test_uat18_passed_deadline_is_treated_as_ended():
    calls = [dict(call_id="CAL-3", application_status="open", closes_at="2026-11-01", last_verified_at="2026-10-15")]
    p = product(availability_status="unknown")
    assert one(bundle(p, calls=calls)).outcome == "not_currently_open"


def test_uat19_score_never_overrides_hard_failure_and_ordering_follows_outcome():
    good = bundle(product(product_id="PRD-A", name="A"), docs=[doc("bank_statements_6m")])
    bad = bundle(product(product_id="PRD-B", name="B", purposes=["working_capital"], stages=["growth"]),
                 rules=[rule("collateral_available", "is_false")])
    docs_gap = bundle(product(product_id="PRD-C", name="C", last_verified_at="2026-11-16"), docs=[doc("tax_compliance_cert")])
    out = run_match([bad, docs_gap, good], GOOD, ["bank_statements_6m"], PARENTS, TODAY)
    outcomes = [(r["product_id"], r["outcome"], r["score"]) for r in out["results"]]
    assert outcomes[0][1] == "eligible_ready" and outcomes[1][1] == "eligible_docs_missing"
    assert outcomes[-1] == ("PRD-B", "ineligible", None)


def test_uat20_soft_rule_failure_flags_but_does_not_exclude():
    prof = {**GOOD, "years_operating": 1}
    r = one(bundle(rules=[rule("years_operating", "gte", 2, kind="soft")]), prof)
    assert r.outcome == "pending_verification"


def test_uat21_group_document_satisfied_by_specific_child_document():
    r = one(bundle(docs=[doc("grp_bank_statements")]), GOOD, ("bank_statements_6m",))
    assert r.outcome == "eligible_ready"


@pytest.mark.parametrize("age,expected", [(17, "ineligible"), (18, "eligible_ready"), (35, "eligible_ready"), (36, "ineligible")])
def test_uat22_between_boundaries_inclusive(age, expected):
    prof = {**GOOD, "founder_age": age}
    r = one(bundle(rules=[rule("founder_age", "between", [18, 35])], docs=[doc("bank_statements_6m")]), prof)
    assert r.outcome == expected
