"""JSON API v1. Authentication: session cookie (browser) or `Authorization: Bearer <api key>`.

The approved-products feed is the integration contract for the recommendation engine and partner channels:
published + verified + non-demo records only, stable IDs, rule version and last-verified dates, no SME data.
OpenAPI schema: /api/v1/openapi.json, interactive docs: /api/docs.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from a2f.auth import can
from a2f.db import DB
from a2f.matching.engine import run_match
from a2f.matching.service import derive_profile, document_parents, load_bundles
from a2f.web.core import get_db, require, require_user
from a2f.web.routes_catalogue import explorer_query

router = APIRouter(prefix="/api/v1", tags=["v1"])


class Rule(BaseModel):
    rule_id: str
    attribute: str
    operator: str
    value: Any = None
    currency: str | None = None
    applies_if: dict | None = None
    rule_kind: Literal["hard", "soft"]
    basis: Literal["published", "interpreted", "assumed"]
    criterion_text: str
    rule_version: int


class DocumentRequirement(BaseModel):
    document_code: str
    stage: Literal["application", "due_diligence", "stage_triggered", "not_stated"]
    requirement_basis: str
    mandatory: bool


class Call(BaseModel):
    call_id: str
    name: str
    opens_at: date | None = None
    closes_at: date | None = None
    application_status: str
    official_url: str | None = None
    last_verified_at: str | None = None


class ApprovedProduct(BaseModel):
    product_id: str = Field(description="Stable product ID (PRD-nnnnnn). Never reused.")
    institution_id: str
    institution_name: str
    institution_type: str
    name: str
    instrument_class: str
    instrument_type: str
    access_route: str
    countries: list[str]
    purposes: list[str]
    sectors: list[str]
    stages: list[str]
    target_groups: list[str]
    ticket_min: float | None = None
    ticket_max: float | None = None
    ticket_currency: str | None = None
    availability_status: str
    application_url: str | None = None
    official_source_url: str | None = None
    last_verified_at: str | None = None
    version: int
    rules: list[Rule] = Field(description="Approved rules only")
    documents: list[DocumentRequirement]
    calls: list[Call]


class Feed(BaseModel):
    schema_version: Literal["a2f.approved_products.v1"] = "a2f.approved_products.v1"
    generated_at: str
    rules_fingerprint: str
    count: int
    items: list[ApprovedProduct]


@router.get("/feed/approved-products", response_model=Feed, summary="Approved-products feed (recommendation-engine contract)")
def approved_feed(country: str | None = None, user=Depends(require("exports.published")), db: DB = Depends(get_db)):
    bundles = [b for b in load_bundles(db, scope="published_only", country=country) if not b["product"]["is_demo"]]
    from a2f.matching.engine import fingerprint
    items = []
    for b in bundles:
        p = b["product"]
        items.append(ApprovedProduct(
            product_id=p["product_id"], institution_id=p["institution_id"], institution_name=p["institution_name"],
            institution_type=db.scalar("SELECT institution_type FROM institution WHERE institution_id = :i", i=p["institution_id"]),
            name=p["name"], instrument_class=p["instrument_class"], instrument_type=p["instrument_type"], access_route=p["access_route"],
            countries=[c["country_iso2"] for c in b["coverage"]], purposes=p["purposes"], sectors=p["sectors"], stages=p["stages"],
            target_groups=p["target_groups"], ticket_min=p["ticket_min"], ticket_max=p["ticket_max"], ticket_currency=p["ticket_currency"],
            availability_status=p["availability_status"], application_url=p["application_url"], official_source_url=p["official_source_url"],
            last_verified_at=str(p["last_verified_at"]) if p["last_verified_at"] else None, version=p["version"],
            rules=[Rule(**{k: r[k] for k in Rule.model_fields}) for r in b["rules"] if r["review_state"] == "approved"],
            documents=[DocumentRequirement(**{k: d[k] for k in DocumentRequirement.model_fields}) for d in b["documents"] if d["review_state"] != "rejected"],
            calls=[Call(**{**{k: c.get(k) for k in Call.model_fields}, "last_verified_at": str(c["last_verified_at"]) if c.get("last_verified_at") else None})
                   for c in b["calls"] if c["publication_state"] == "published"]))
    db.audit("api.feed", detail={"count": len(items), "country": country})
    return Feed(generated_at=date.today().isoformat(), rules_fingerprint=fingerprint(bundles), count=len(items), items=items)


@router.get("/products", summary="Search products (internal roles see all states; external viewers see published only)")
def products(request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    f = {k: v for k, v in request.query_params.items()}
    if user["role"] == "external_viewer":
        f["published_only"] = "1"
        f.pop("include_demo", None)
    rows = explorer_query(db, f, limit=int(f.get("limit", 200)))
    return {"count": len(rows), "items": rows}


@router.get("/products/{pid}")
def product(pid: str, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    b = load_bundles(db, scope="include_unverified", product_ids=[pid])
    if not b:
        raise HTTPException(404, "not found or not visible to this role")
    b = b[0]
    if not can(user["role"], "catalogue.read_internal"):
        b["rules"] = [r for r in b["rules"] if r["review_state"] == "approved"]
    return b


@router.get("/institutions")
def institutions(user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    cols = "institution_id, display_name, institution_type, homepage_url, hq_country, verification_status, publication_state, last_verified_at"
    return db.all(f"SELECT {cols} FROM institution WHERE merged_into IS NULL ORDER BY display_name")


class MatchRequest(BaseModel):
    profile: dict = Field(description="SME attributes keyed by sme_attribute code. Not stored by this endpoint.")
    documents_held: list[str] = []
    scope: Literal["published_only", "include_unverified"] = "published_only"


@router.post("/match", summary="Stateless match (advisor/admin). Nothing is stored; use the web workspace for consented, saved runs.")
def match(req: MatchRequest, user=Depends(require("match.use")), db: DB = Depends(get_db)):
    prof = derive_profile(req.profile)
    bundles = load_bundles(db, scope=req.scope, country=prof.get("country"))
    out = run_match(bundles, prof, req.documents_held, document_parents(db))
    db.audit("api.match", detail={"scope": req.scope, "counts": out["counts"]})
    return out


@router.get("/candidates")
def candidates(status: str = "open", user=Depends(require("discovery.read")), db: DB = Depends(get_db)):
    where = "status IN ('discovered','triaged','needs_verification','verified')" if status == "open" else "status = :s"
    return db.all(f"SELECT * FROM discovery_candidate WHERE {where} ORDER BY created_at DESC LIMIT 500", s=status)


@router.get("/me")
def me(user=Depends(require_user)):
    return {k: user.get(k) for k in ("user_id", "display_name", "role")}
