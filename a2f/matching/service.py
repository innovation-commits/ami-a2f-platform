"""Load catalogue bundles from the database, run the engine, persist match runs."""
from __future__ import annotations

import json
from datetime import date

from a2f.config import ENGINE_VERSION
from a2f.db import DB
from a2f.matching.engine import run_match


def derive_profile(attrs: dict) -> dict:
    """Add derived fields the engine uses for soft ranking (never for hard gates)."""
    p = dict(attrs)
    tg = set(p.get("target_groups") or [])
    if p.get("women_owned_or_led") is True or (p.get("women_ownership_pct") or 0) >= 51:
        tg.add("women")
    age = p.get("founder_age")
    if isinstance(age, (int, float)) and 18 <= age <= 35:
        tg.add("youth")
    if p.get("group_type") not in (None, "", "not_applicable"):
        tg.add("groups")
    if p.get("sector") == "creative_industries":
        tg.add("creatives")
    p["target_groups"] = sorted(tg)
    return p


def load_bundles(db: DB, scope: str = "published_only", country: str | None = None,
                 product_ids: list[str] | None = None) -> list[dict]:
    where = ["p.publication_state NOT IN ('retired','superseded')", "i.operating_status <> 'inactive'"]
    params: dict = {}
    if scope == "published_only":
        where.append("p.publication_state = 'published' AND p.verification_status = 'verified'")
    if country:
        where.append("EXISTS (SELECT 1 FROM product_coverage pc WHERE pc.product_id = p.product_id AND pc.country_iso2 = :c)")
        params["c"] = country
    if product_ids:
        where.append("p.product_id = ANY(:ids)")
        params["ids"] = product_ids
    products = db.all(f"""SELECT p.*, i.display_name AS institution_name FROM finance_product p
                          JOIN institution i ON i.institution_id = p.institution_id
                          WHERE {' AND '.join(where)} ORDER BY p.product_id""", **params)
    if not products:
        return []
    ids = [p["product_id"] for p in products]
    cov = db.all("SELECT * FROM product_coverage WHERE product_id = ANY(:ids)", ids=ids)
    rules = db.all("""SELECT r.*, e.url_or_file AS source_url, e.observed_at AS evidence_date
                      FROM eligibility_rule r LEFT JOIN evidence e ON e.evidence_id = r.evidence_id
                      WHERE r.product_id = ANY(:ids)""", ids=ids)
    calls = db.all("SELECT * FROM opportunity_call WHERE product_id = ANY(:ids) AND publication_state NOT IN ('retired','superseded')", ids=ids)
    docs = db.all("""SELECT d.*, t.label FROM document_requirement d
                     JOIN taxonomy_term t ON t.taxonomy = 'document_type' AND t.code = d.document_code
                     WHERE d.product_id = ANY(:ids) AND d.review_state <> 'rejected'""", ids=ids)
    by = lambda rows: {pid: [r for r in rows if r["product_id"] == pid] for pid in ids}  # noqa: E731
    cov_b, rules_b, calls_b, docs_b = by(cov), by(rules), by(calls), by(docs)
    # psycopg decodes jsonb columns (rule value, applies_if) into Python objects already.
    return [{"product": p, "institution_name": p["institution_name"], "coverage": cov_b[p["product_id"]],
             "rules": rules_b[p["product_id"]], "calls": calls_b[p["product_id"]], "documents": docs_b[p["product_id"]]}
            for p in products]


def document_parents(db: DB) -> dict[str, str]:
    return {r["code"]: r["parent_code"] for r in
            db.all("SELECT code, parent_code FROM taxonomy_term WHERE taxonomy = 'document_type' AND parent_code IS NOT NULL")}


def match_profile(db: DB, sme_profile_id: str, scope: str = "published_only", today: date | None = None) -> dict:
    sme = db.one("SELECT * FROM sme_profile WHERE sme_profile_id = :i", i=sme_profile_id)
    if not sme:
        raise PermissionError("SME profile not found or not visible to this user")
    profile = derive_profile(sme["attributes"])
    bundles = load_bundles(db, scope=scope, country=profile.get("country"))
    out = run_match(bundles, profile, sme["documents_held"], document_parents(db), today)
    out["catalogue_scope"] = scope
    out["candidates_considered"] = len(bundles)
    run_id = db.scalar(
        """INSERT INTO match_run(sme_profile_id, created_by, engine_version, catalogue_scope, rules_fingerprint,
                                 profile_snapshot, results)
           VALUES (:s, :u, :v, :scope, :fp, CAST(:p AS jsonb), CAST(:r AS jsonb)) RETURNING match_run_id""",
        s=sme_profile_id, u=db.user_id, v=ENGINE_VERSION, scope=scope, fp=out["rules_fingerprint"],
        p=json.dumps({"attributes": sme["attributes"], "documents_held": sme["documents_held"]}),
        r=json.dumps(out, default=str))
    db.audit("match.run", "match_run", run_id, {"sme_profile_id": sme_profile_id, "scope": scope, "counts": out["counts"]})
    out["match_run_id"] = run_id
    return out


def flag_stale_runs(db: DB, product_id: str, reason: str) -> int:
    """Mark earlier match runs that included a product as stale after a material change (PRD §9)."""
    return db.exec("""UPDATE match_run SET stale = true, stale_reason = :r
                      WHERE NOT stale AND results::text LIKE :pat""", r=reason, pat=f'%"{product_id}"%')
