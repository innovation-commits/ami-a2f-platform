"""SME matching engine (pure functions; no database access).

Decision order (PRD §9; see docs/matching_spec.md):

  Gate 1  Eligibility. Structural gates (country, sub-national location, instrument, ticket size) and every
          eligibility rule are evaluated to pass / fail / unknown / not_applicable.
          A failure counts as a HARD EXCLUSION only when it is *authoritative*:
             rule_kind = hard AND basis = published AND review_state = approved   (rules)
             product verification_status = verified                               (structural gates)
          Any other failure, every unknown, and every missing SME answer become "verification required".
          Unknown never equals pass.
  Gate 1b Availability. Closed or presumed-expired with no open call -> NOT CURRENTLY OPEN.
          Unknown / unverified availability -> verification required.
  Gate 2  Readiness. Only for products with no exclusions and no open questions: application-stage
          mandatory documents the SME lacks -> ELIGIBLE, DOCUMENTS MISSING. Due-diligence and stage-triggered
          documents are listed as "prepare later" and never block.
  Gate 3  Ranking. A suitability score is computed only for products that are not ineligible. It orders
          results; it can never change an outcome.

Outcomes:
  ineligible | not_currently_open | pending_verification | eligible_docs_missing | eligible_ready
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from a2f.config import ENGINE_VERSION

OUTCOME_ORDER = ["eligible_ready", "eligible_docs_missing", "pending_verification", "not_currently_open", "ineligible"]
OUTCOME_LABEL = {
    "eligible_ready": "Eligible and ready to apply",
    "eligible_docs_missing": "Eligible, documents missing",
    "pending_verification": "Likely eligible, verification required",
    "not_currently_open": "Not currently open",
    "ineligible": "Not eligible",
}
LIVE = {"open", "rolling", "upcoming"}
DEAD = {"closed", "presumed_expired"}


@dataclass
class RuleCheck:
    check: str                 # rule id or structural gate name
    criterion: str
    attribute: str | None
    expected: Any
    observed: Any
    result: str                # pass | fail | unknown | not_applicable
    authoritative: bool        # True only for approved published hard rules / verified product facts
    reason_type: str | None = None   # profile_gap | rule_unverified | rule_soft | product_unverified | currency_mismatch
    source_url: str | None = None
    evidence_date: str | None = None
    next_action: str | None = None


@dataclass
class ProductResult:
    product_id: str
    product_name: str
    institution_name: str
    outcome: str
    outcome_label: str
    score: float | None
    score_breakdown: dict
    checks: list[RuleCheck]
    availability: dict
    documents_missing: list[dict]
    documents_later: list[dict]
    open_questions: list[str]
    official_url: str | None
    application_route: str | None
    last_verified_at: str | None
    is_demo: bool = False
    insufficient_evidence: bool = False
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- primitives
def _missing(v: Any) -> bool:
    return v is None or v == "" or v == []


def compare(operator: str, observed: Any, expected: Any) -> bool:
    if operator == "eq":
        return observed == expected
    if operator == "neq":
        return observed != expected
    if operator == "in":
        if isinstance(observed, list):
            return any(o in expected for o in observed)
        return observed in expected
    if operator == "not_in":
        if isinstance(observed, list):
            return all(o not in expected for o in observed)
        return observed not in expected
    if operator == "gte":
        return float(observed) >= float(expected)
    if operator == "lte":
        return float(observed) <= float(expected)
    if operator == "between":
        lo, hi = expected
        return float(lo) <= float(observed) <= float(hi)
    if operator == "is_true":
        return observed is True
    if operator == "is_false":
        return observed is False
    if operator == "contains_any":
        return bool(set(observed or []) & set(expected or []))
    raise ValueError(f"unknown operator {operator}")


def observe(profile: dict, attribute: str, currency: str | None) -> tuple[Any, str | None]:
    """Return (value, problem). Money attributes are {'amount', 'currency'}; no FX conversion is invented."""
    v = profile.get(attribute)
    if isinstance(v, dict) and "amount" in v:
        if _missing(v.get("amount")):
            return None, "profile_gap"
        if currency and v.get("currency") and v["currency"] != currency:
            return None, "currency_mismatch"
        return v["amount"], None
    if _missing(v):
        return None, "profile_gap"
    return v, None


def describe(operator: str, value: Any, currency: str | None = None) -> str:
    cur = f" {currency}" if currency else ""
    lst = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
    if operator == "between" and isinstance(value, list) and len(value) == 2:
        return f"{value[0]}–{value[1]}{cur}"
    simple = {"eq": f"= {value}", "neq": f"≠ {value}", "in": f"one of: {lst}", "not_in": f"not: {lst}",
              "gte": f"≥ {value}{cur}", "lte": f"≤ {value}{cur}", "is_true": "Yes", "is_false": "No",
              "contains_any": f"any of: {lst}"}
    return simple.get(operator, f"{operator} {lst}")


# ---------------------------------------------------------------- evaluation
def evaluate_rule(rule: dict, profile: dict, product_url: str | None) -> RuleCheck:
    authoritative = (rule["rule_kind"] == "hard" and rule["basis"] == "published" and rule["review_state"] == "approved")
    base = dict(check=rule["rule_id"], criterion=rule["criterion_text"], attribute=rule["attribute"],
                expected=describe(rule["operator"], rule.get("value"), rule.get("currency")),
                authoritative=authoritative, source_url=rule.get("source_url") or product_url,
                evidence_date=_iso(rule.get("evidence_date")))
    cond = rule.get("applies_if")
    if cond:
        cv, cprob = observe(profile, cond["attribute"], cond.get("currency"))
        if cprob:
            return RuleCheck(**base, observed=None, result="unknown", reason_type="profile_gap",
                             next_action=f"Answer '{cond['attribute']}' to know whether this rule applies")
        if not compare(cond["operator"], cv, cond.get("value")):
            return RuleCheck(**base, observed=cv, result="not_applicable")
    val, prob = observe(profile, rule["attribute"], rule.get("currency"))
    if prob == "profile_gap":
        return RuleCheck(**base, observed=None, result="unknown", reason_type="profile_gap",
                         next_action=f"Collect '{rule['attribute']}' from the SME")
    if prob == "currency_mismatch":
        return RuleCheck(**base, observed=profile.get(rule["attribute"]), result="unknown", reason_type="currency_mismatch",
                         next_action=f"Express the amount in {rule.get('currency')} or confirm with the funder")
    try:
        ok = compare(rule["operator"], val, rule.get("value"))
    except (TypeError, ValueError):
        return RuleCheck(**base, observed=val, result="unknown", reason_type="profile_gap",
                         next_action="Value could not be compared; check the SME answer format")
    if ok:
        return RuleCheck(**base, observed=val, result="pass")
    rt = None if authoritative else ("rule_soft" if rule["rule_kind"] == "soft" else "rule_unverified")
    na = None if authoritative else "Confirm this criterion against the current official source before excluding"
    return RuleCheck(**base, observed=val, result="fail", reason_type=rt, next_action=na)


def structural_checks(product: dict, coverage: list[dict], profile: dict) -> list[RuleCheck]:
    verified = product["verification_status"] == "verified"
    url = product.get("official_source_url")
    ev = _iso(product.get("last_verified_at"))
    out: list[RuleCheck] = []

    def mk(name, crit, attr, exp, obs, ok, gap=False, action=None):
        if gap:
            return RuleCheck(name, crit, attr, exp, obs, "unknown", False, "profile_gap", url, ev, action)
        if ok:
            return RuleCheck(name, crit, attr, exp, obs, "pass", verified, None, url, ev)
        return RuleCheck(name, crit, attr, exp, obs, "fail", verified, None if verified else "product_unverified", url, ev,
                         None if verified else "Product facts are unverified; confirm before excluding")

    countries = [c["country_iso2"] for c in coverage]
    c = profile.get("country")
    out.append(mk("gate.country", "Product is offered in the SME's country", "country", countries or "not recorded", c,
                  bool(countries) and c in countries, gap=_missing(c) or not countries,
                  action="Record product coverage" if not countries else "Collect SME country"))
    if c and c in countries:
        tags = next((cv["location_tags"] for cv in coverage if cv["country_iso2"] == c), [])
        if tags:
            loc = profile.get("location_tag")
            out.append(mk("gate.location", "SME is located in the product's eligible area", "location_tag", tags, loc,
                          loc in tags, gap=_missing(loc), action="Collect SME sub-national location"))
    acc = profile.get("instruments_acceptable")
    if not _missing(acc):
        ic = product["instrument_class"]
        ok = ic in acc or ic == "non_financial" or (ic == "hybrid" and bool(acc))
        out.append(mk("gate.instrument", "SME will consider this type of finance", "instruments_acceptable", ic, acc, ok))
    amt = profile.get("funding_amount")
    tmin, tmax, tcur = product.get("ticket_min"), product.get("ticket_max"), product.get("ticket_currency")
    if (tmin is not None or tmax is not None) and isinstance(amt, dict) and not _missing(amt.get("amount")):
        if amt.get("currency") != tcur:
            out.append(RuleCheck("gate.amount", "Requested amount fits the published ticket range", "funding_amount",
                                 _range(tmin, tmax, tcur), amt, "unknown", False, "currency_mismatch", url, ev,
                                 f"Ticket is in {tcur}; no exchange rate is applied automatically"))
        else:
            a = float(amt["amount"])
            ok = (tmin is None or a >= float(tmin)) and (tmax is None or a <= float(tmax))
            out.append(mk("gate.amount", "Requested amount fits the published ticket range", "funding_amount",
                          _range(tmin, tmax, tcur), amt, ok))
    return out


def availability_state(product: dict, calls: list[dict], today: date) -> dict:
    """Combine product availability and its calls. Only verified states count as live."""
    live_calls, dead_calls, unknown_calls = [], [], []
    for c in calls:
        st = c["application_status"]
        closes = _date(c.get("closes_at"))
        if st in LIVE and c.get("last_verified_at") and (closes is None or closes >= today):
            live_calls.append(c)
        elif st in DEAD or (closes is not None and closes < today):
            dead_calls.append(c)
        else:
            unknown_calls.append(c)
    pst = product["availability_status"]
    p_live = pst in LIVE and product.get("last_verified_at")
    if live_calls or (p_live and not calls):
        state = "available"
    elif p_live and calls and not unknown_calls and dead_calls:
        state = "available"            # evergreen product; past calls do not close the product
    elif pst in DEAD and not live_calls and not unknown_calls:
        state = "closed"
    elif not live_calls and dead_calls and not unknown_calls and pst == "unknown":
        state = "closed_calls_only"    # every known call has ended; product availability itself unverified
    else:
        state = "unverified"
    soonest = min((_date(c["closes_at"]) for c in live_calls if c.get("closes_at")), default=None)
    return {"state": state, "product_status": pst, "live_calls": [c["call_id"] for c in live_calls],
            "closed_calls": [c["call_id"] for c in dead_calls], "unverified_calls": [c["call_id"] for c in unknown_calls],
            "closes_at": soonest.isoformat() if soonest else None}


def readiness(requirements: list[dict], docs_held: set[str], parents: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Application-stage mandatory documents the SME lacks, and documents to prepare later."""
    missing, later = [], []
    for r in requirements:
        code = r["document_code"]
        if r["stage"] == "not_stated":
            continue
        if code == "grp_application_profile":
            continue   # completing the funder's own form is an application step, not a held document
        held = code in docs_held or (code.startswith("grp_") and any(parents.get(d) == code for d in docs_held))
        item = {"document_code": code, "label": r.get("label", code), "stage": r["stage"], "basis": r["requirement_basis"]}
        if r["stage"] == "application" and r["mandatory"]:
            if not held:
                missing.append(item)
        elif not held:
            later.append(item)
    return missing, later


def score(product: dict, profile: dict, checks: list[RuleCheck], avail: dict, today: date) -> tuple[float, dict]:
    """Suitability score 0–100 used for ordering only. Never changes an outcome."""
    b = {}
    purpose = profile.get("purpose")
    b["purpose_fit"] = 25 if purpose and purpose in (product.get("purposes") or []) else (8 if not purpose else 0)
    amt = next((c for c in checks if c.check == "gate.amount"), None)
    b["amount_fit"] = 20 if (amt and amt.result == "pass") else (8 if amt is None or amt.result == "unknown" else 0)
    stage = profile.get("stage")
    b["stage_fit"] = 15 if stage and stage in (product.get("stages") or []) else (5 if not stage else 0)
    tg = set(profile.get("target_groups") or [])
    b["target_group_fit"] = 10 if tg & set(product.get("target_groups") or []) else 0
    b["access_route"] = 10 if product.get("access_route") in ("direct", "digital") else 5
    lv = _date(product.get("last_verified_at"))
    if lv:
        age = (today - lv).days
        b["evidence_freshness"] = 20 if age <= 30 else (12 if age <= 90 else 4)
    else:
        b["evidence_freshness"] = 0
    return float(sum(b.values())), b


def evaluate_product(bundle: dict, profile: dict, docs_held: set[str], parents: dict[str, str], today: date) -> ProductResult:
    p = bundle["product"]
    checks = structural_checks(p, bundle["coverage"], profile)
    checks += [evaluate_rule(r, profile, p.get("official_source_url")) for r in bundle["rules"]
               if r["review_state"] not in ("rejected", "superseded")]
    avail = availability_state(p, bundle["calls"], today)
    hard_fail = [c for c in checks if c.result == "fail" and c.authoritative]
    soft_fail = [c for c in checks if c.result == "fail" and not c.authoritative]
    unknown = [c for c in checks if c.result == "unknown"]
    hard_rules = [r for r in bundle["rules"] if r["rule_kind"] == "hard" and r["review_state"] not in ("rejected", "superseded")]
    insufficient = not hard_rules
    questions: list[str] = []
    notes: list[str] = []
    if p["verification_status"] != "verified":
        questions.append("Product record is not yet verified against a current official source")
    if insufficient:
        questions.append("No eligibility rules are recorded for this product (insufficient evidence)")
    for c in soft_fail:
        questions.append(f"Possible mismatch to confirm: {c.criterion} (SME: {c.observed})")
    for c in unknown:
        if c.reason_type == "profile_gap":
            questions.append(f"Missing SME information: {c.attribute}")
        elif c.reason_type == "currency_mismatch":
            questions.append(f"Currency differs for '{c.attribute}'; confirm with funder")
    unapproved = [r for r in hard_rules if r["review_state"] != "approved" or r["basis"] != "published"]
    if unapproved and not soft_fail:
        questions.append(f"{len(unapproved)} eligibility rule(s) not yet approved by a reviewer")
    if avail["state"] == "unverified":
        questions.append("Application availability not verified")

    missing, later = readiness(bundle["documents"], docs_held, parents)
    if hard_fail:
        outcome = "ineligible"
        if avail["state"] in ("closed", "closed_calls_only"):
            notes.append("Also not currently open")
    elif avail["state"] in ("closed", "closed_calls_only"):
        outcome = "not_currently_open"
    elif questions:
        outcome = "pending_verification"
    elif missing:
        outcome = "eligible_docs_missing"
    else:
        outcome = "eligible_ready"
    sc, sb = (None, {}) if outcome == "ineligible" else score(p, profile, checks, avail, today)
    return ProductResult(
        product_id=p["product_id"], product_name=p["name"], institution_name=bundle.get("institution_name", ""),
        outcome=outcome, outcome_label=OUTCOME_LABEL[outcome], score=sc, score_breakdown=sb, checks=checks,
        availability=avail, documents_missing=missing, documents_later=later, open_questions=questions,
        official_url=p.get("application_url") or p.get("official_source_url"), application_route=p.get("application_route"),
        last_verified_at=_iso(p.get("last_verified_at")), is_demo=bool(p.get("is_demo")),
        insufficient_evidence=insufficient, notes=notes)


def run_match(bundles: list[dict], profile: dict, docs_held: list[str], parents: dict[str, str],
              today: date | None = None) -> dict:
    today = today or date.today()
    held = set(docs_held or [])
    results = [evaluate_product(b, profile, held, parents, today) for b in bundles]
    results.sort(key=lambda r: (OUTCOME_ORDER.index(r.outcome), -(r.score or 0), r.product_name))
    counts = {o: sum(1 for r in results if r.outcome == o) for o in OUTCOME_ORDER}
    return {"engine_version": ENGINE_VERSION, "as_of": today.isoformat(), "counts": counts,
            "rules_fingerprint": fingerprint(bundles), "results": [as_dict(r) for r in results]}


def fingerprint(bundles: list[dict]) -> str:
    """Stable hash of every rule, product fact and call state used. Changes when the catalogue changes."""
    parts = []
    for b in sorted(bundles, key=lambda x: x["product"]["product_id"]):
        p = b["product"]
        parts.append([p["product_id"], p.get("version"), p["verification_status"], p["availability_status"],
                      sorted((r["rule_id"], r.get("rule_version"), r["review_state"]) for r in b["rules"]),
                      sorted((c["call_id"], c["application_status"]) for c in b["calls"])])
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:16]


def as_dict(r: ProductResult) -> dict:
    d = r.__dict__.copy()
    d["checks"] = [c.__dict__ for c in r.checks]
    return d


def _range(lo, hi, cur):
    lo_s = f"{float(lo):,.0f}" if lo is not None else "…"
    hi_s = f"{float(hi):,.0f}" if hi is not None else "…"
    return f"{lo_s}–{hi_s} {cur}"


def _date(v) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _iso(v) -> str | None:
    d = _date(v)
    return d.isoformat() if d else None
