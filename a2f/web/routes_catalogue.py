"""Dashboard, opportunity explorer, product / institution / call detail, programme views, exports."""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse

from a2f.auth import can
from a2f.config import get_settings
from a2f.db import DB
from a2f.governance import workflow as wf
from a2f.web.core import check_csrf, current_user, flash, get_db, render, require, require_user

router = APIRouter()

SORTS = {"name": "p.name", "closing": "next_close NULLS LAST, p.name", "verified": "p.last_verified_at DESC NULLS LAST, p.name",
         "ticket": "p.ticket_max DESC NULLS LAST, p.name", "updated": "p.updated_at DESC"}


def taxonomy(db: DB, tax: str) -> list[dict]:
    return db.all("SELECT code, label FROM taxonomy_term WHERE taxonomy = :t AND active ORDER BY sort_order, label", t=tax)


def catalogue_stats(include_demo: bool = False) -> dict:
    """Aggregate counts for the landing and home pages. Aggregates only: no record-level data."""
    from a2f.db import system_session
    demo = "" if include_demo else "AND NOT p.is_demo"
    with system_session() as db:
        k = db.one(f"""SELECT count(DISTINCT p.product_id) AS products,
                              count(DISTINCT p.institution_id) AS institutions,
                              count(DISTINCT p.product_id) FILTER (WHERE p.verification_status = 'verified') AS verified,
                              count(DISTINCT pc.country_iso2) AS countries
                       FROM finance_product p LEFT JOIN product_coverage pc USING (product_id)
                       WHERE p.publication_state NOT IN ('retired','superseded') {demo}""")
        k["institutions"] = db.scalar("SELECT count(*) FROM institution WHERE NOT is_demo AND merged_into IS NULL")
        k["calls"] = db.scalar("SELECT count(*) FROM opportunity_call WHERE NOT is_demo")
        k["by_class"] = db.all(f"""SELECT t.code, t.label, count(p.product_id) AS n FROM taxonomy_term t
                                   LEFT JOIN finance_product p ON p.instrument_class = t.code AND p.publication_state NOT IN ('retired','superseded') {demo}
                                   WHERE t.taxonomy = 'instrument_class' GROUP BY t.code, t.label, t.sort_order ORDER BY t.sort_order""")
        k["by_country"] = db.all(f"""SELECT c.iso2, c.name, count(DISTINCT p.product_id) AS n, count(DISTINCT p.institution_id) AS inst
                                     FROM product_coverage pc JOIN finance_product p USING (product_id) JOIN country c ON c.iso2 = pc.country_iso2
                                     WHERE p.publication_state NOT IN ('retired','superseded') {demo}
                                     GROUP BY c.iso2, c.name ORDER BY n DESC, c.name""")
        k["by_sector"] = db.all(f"""SELECT t.code, t.label, count(*) AS n FROM finance_product p, unnest(p.sectors) s(code)
                                    JOIN taxonomy_term t ON t.taxonomy = 'sector' AND t.code = s.code
                                    WHERE p.publication_state NOT IN ('retired','superseded') {demo}
                                    GROUP BY t.code, t.label ORDER BY n DESC LIMIT 10""")
        k["by_type"] = db.all("""SELECT t.code, t.label, count(i.institution_id) AS n FROM institution i
                                 JOIN taxonomy_term t ON t.taxonomy = 'institution_type' AND t.code = i.institution_type
                                 WHERE NOT i.is_demo AND i.merged_into IS NULL GROUP BY t.code, t.label ORDER BY n DESC LIMIT 8""")
        k["by_target"] = db.all(f"""SELECT t.code, t.label, count(*) AS n FROM finance_product p, unnest(p.target_groups) g(code)
                                    JOIN taxonomy_term t ON t.taxonomy = 'target_group' AND t.code = g.code
                                    WHERE p.publication_state NOT IN ('retired','superseded') {demo}
                                    GROUP BY t.code, t.label ORDER BY n DESC LIMIT 8""")
    return k


@router.get("/")
def home(request: Request):
    """Public landing page for visitors; directory home for signed-in AMI staff."""
    user = current_user(request)
    stats = catalogue_stats()
    if not user:
        return render(request, "landing.html", {"s": stats})
    from a2f.auth import can
    from a2f.db import session
    with session(user["role"], user["user_id"]) as db:
        recent = db.all("""SELECT i.institution_id, i.display_name, i.institution_type, i.verification_status, t.label AS type_label,
                              (SELECT count(*) FROM finance_product p WHERE p.institution_id = i.institution_id) AS products,
                              (SELECT array_agg(DISTINCT pc.country_iso2) FROM finance_product p JOIN product_coverage pc USING (product_id)
                               WHERE p.institution_id = i.institution_id) AS countries
                           FROM institution i LEFT JOIN taxonomy_term t ON t.taxonomy = 'institution_type' AND t.code = i.institution_type
                           WHERE NOT i.is_demo AND i.merged_into IS NULL ORDER BY i.updated_at DESC, i.display_name LIMIT 8""")
        deadlines = db.all("""SELECT c.call_id, c.name, c.closes_at, c.application_status, c.verification_status, c.product_id,
                                 i.display_name AS institution
                              FROM opportunity_call c JOIN institution i USING (institution_id)
                              WHERE NOT c.is_demo AND c.closes_at >= current_date ORDER BY c.closes_at LIMIT 6""")
        queue = db.scalar("SELECT count(*) FROM discovery_candidate WHERE status IN ('discovered','triaged','needs_verification','verified')") \
            if can(user["role"], "discovery.read") else None
    return render(request, "home.html", {"s": stats, "recent": recent, "deadlines": deadlines, "queue": queue})


@router.get("/dashboard")
def dashboard(request: Request, user=Depends(require("dashboard.read")), db: DB = Depends(get_db)):
    s = get_settings()
    today = date.today()
    k = db.one("""SELECT
        count(*) FILTER (WHERE publication_state = 'published' AND NOT is_demo) AS published,
        count(*) FILTER (WHERE verification_status <> 'verified' AND NOT is_demo) AS unverified,
        count(*) FILTER (WHERE NOT is_demo) AS total,
        count(*) FILTER (WHERE publication_state = 'published' AND NOT is_demo
                         AND (last_verified_at IS NULL OR last_verified_at < now() - make_interval(days => :d))) AS stale
        FROM finance_product""", d=s.stale_days_product)
    k["institutions"] = db.scalar("SELECT count(*) FROM institution WHERE NOT is_demo AND merged_into IS NULL")
    k["queue"] = db.scalar("SELECT count(*) FROM discovery_candidate WHERE status IN ('discovered','triaged','needs_verification','verified')") if can(user["role"], "discovery.read") else None
    k["sources_bad"] = db.scalar("SELECT count(*) FROM source WHERE health IN ('failing','blocked','parser_drift','degraded')")
    deadlines = db.all("""SELECT c.call_id, c.name, c.closes_at, c.application_status, c.verification_status, c.is_demo,
                                 i.display_name AS institution, c.product_id
                          FROM opportunity_call c JOIN institution i USING (institution_id)
                          WHERE c.closes_at >= :t AND c.closes_at <= :t2 AND c.application_status NOT IN ('closed')
                          ORDER BY c.closes_at LIMIT 12""", t=today, t2=today + timedelta(days=s.closing_soon_days))
    new_disc = db.all("""SELECT candidate_id, kind, status, extracted->>'title' AS title, extracted->>'display_name' AS dname,
                                created_at, extraction_confidence FROM discovery_candidate
                         WHERE status IN ('discovered','triaged','needs_verification') ORDER BY created_at DESC LIMIT 8""") \
        if can(user["role"], "discovery.read") else []
    coverage = db.all("""SELECT c.iso2, c.name, c.in_scope,
                           count(DISTINCT pc.product_id) FILTER (WHERE NOT p.is_demo) AS products,
                           count(DISTINCT pc.product_id) FILTER (WHERE p.publication_state = 'published' AND NOT p.is_demo) AS published,
                           count(DISTINCT p.institution_id) FILTER (WHERE NOT p.is_demo) AS institutions
                         FROM country c LEFT JOIN product_coverage pc ON pc.country_iso2 = c.iso2
                         LEFT JOIN finance_product p ON p.product_id = pc.product_id
                         GROUP BY c.iso2, c.name, c.in_scope ORDER BY products DESC, c.name""")
    sources = db.all("""SELECT source_id, name, health, last_run_at, last_success_at, consecutive_failures, last_error, active
                        FROM source WHERE active OR health <> 'never_run' ORDER BY
                        CASE health WHEN 'failing' THEN 0 WHEN 'blocked' THEN 1 WHEN 'parser_drift' THEN 2 WHEN 'degraded' THEN 3 ELSE 4 END, name LIMIT 10""")
    notes = db.all("""SELECT * FROM notification WHERE recipient_role IN (:r, 'all') OR :r = 'admin'
                      ORDER BY (read_at IS NULL) DESC, created_at DESC LIMIT 10""", r=user["role"])
    by_status = db.all("""SELECT verification_status, publication_state, count(*) AS n FROM finance_product WHERE NOT is_demo
                          GROUP BY 1, 2 ORDER BY 1, 2""")
    return render(request, "dashboard.html", dict(k=k, deadlines=deadlines, new_disc=new_disc, coverage=coverage, sources=sources,
                                                   notes=notes, by_status=by_status, closing_days=s.closing_soon_days))


def explorer_query(db: DB, f: dict, limit: int = 300) -> list[dict]:
    where, params = ["p.publication_state NOT IN ('superseded')"], {}
    if f.get("q"):
        where.append("(p.name ILIKE :q OR i.display_name ILIKE :q OR coalesce(p.summary,'') ILIKE :q OR coalesce(p.screening_note,'') ILIKE :q "
                     "OR i.display_name % :qr OR p.name % :qr)")
        params.update(q=f"%{f['q']}%", qr=f["q"])
    for key, col in (("instrument_class", "p.instrument_class"), ("verification", "p.verification_status"),
                     ("publication", "p.publication_state"), ("availability", "p.availability_status"),
                     ("institution_type", "i.institution_type"), ("access_route", "p.access_route")):
        if f.get(key):
            where.append(f"{col} = :{key}")
            params[key] = f[key]
    for key, col in (("sector", "p.sectors"), ("stage", "p.stages"), ("target_group", "p.target_groups"), ("purpose", "p.purposes")):
        if f.get(key):
            where.append(f":{key} = ANY({col})")
            params[key] = f[key]
    if f.get("country"):
        where.append("EXISTS (SELECT 1 FROM product_coverage pc WHERE pc.product_id = p.product_id AND pc.country_iso2 = :country)")
        params["country"] = f["country"]
    if f.get("published_only"):
        where.append("p.publication_state = 'published' AND p.verification_status = 'verified'")
    if not f.get("include_demo"):
        where.append("NOT p.is_demo")
    if not f.get("include_retired"):
        where.append("p.publication_state NOT IN ('retired')")
    if not f.get("include_inactive"):
        where.append("i.operating_status <> 'inactive'")
    if f.get("amount"):
        try:
            params["amount"] = float(f["amount"])
            where.append("(p.ticket_min IS NULL OR p.ticket_min <= :amount) AND (p.ticket_max IS NULL OR p.ticket_max >= :amount)")
            if f.get("currency"):
                where.append("(p.ticket_currency IS NULL OR p.ticket_currency = :currency)")
                params["currency"] = f["currency"]
        except ValueError:
            pass
    if f.get("deadline_before"):
        where.append("EXISTS (SELECT 1 FROM opportunity_call c WHERE c.product_id = p.product_id AND c.closes_at <= :db AND c.closes_at >= current_date)")
        params["db"] = f["deadline_before"]
    order = SORTS.get(f.get("sort") or "name", "p.name")
    return db.all(f"""SELECT p.product_id, p.name, p.instrument_class, p.instrument_type, p.ticket_min, p.ticket_max, p.ticket_currency,
                             p.ticket_note, p.availability_status, p.verification_status, p.publication_state, p.last_verified_at,
                             p.last_checked_at, p.is_demo, p.official_source_url, p.sectors, p.target_groups, p.access_route,
                             i.institution_id, i.display_name AS institution, i.institution_type,
                             (SELECT array_agg(country_iso2 ORDER BY country_iso2) FROM product_coverage pc WHERE pc.product_id = p.product_id) AS countries,
                             (SELECT min(closes_at) FROM opportunity_call c WHERE c.product_id = p.product_id AND c.closes_at >= current_date) AS next_close
                      FROM finance_product p JOIN institution i ON i.institution_id = p.institution_id
                      WHERE {' AND '.join(where)} ORDER BY {order} LIMIT {int(limit)}""", **params)


FILTER_KEYS = ("q", "country", "instrument_class", "sector", "stage", "target_group", "purpose", "verification", "publication",
               "availability", "institution_type", "access_route", "sort", "published_only", "include_demo", "include_retired", "include_inactive",
               "amount", "currency", "deadline_before")


@router.get("/explore")
def explore(request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    f = {k: request.query_params.get(k) for k in FILTER_KEYS if request.query_params.get(k)}
    if user["role"] == "external_viewer":
        f["published_only"] = "1"
    rows = explorer_query(db, f)
    ctx = dict(rows=rows, f=f, shortlist=request.session.get("shortlist", []),
               tax={t: taxonomy(db, t) for t in ("instrument_class", "sector", "stage", "target_group", "purpose", "institution_type", "access_route")},
               countries=db.all("SELECT iso2, name FROM country ORDER BY name"), saved=request.session.get("saved_views", {}))
    if request.headers.get("hx-request"):
        return render(request, "_explore_rows.html", ctx)
    return render(request, "explore.html", ctx)


@router.post("/explore/save-view", dependencies=[Depends(check_csrf)])
def save_view(request: Request, name: str = Form(...), query: str = Form(""), user=Depends(require_user)):
    views = request.session.get("saved_views", {})
    views[name[:60]] = query
    request.session["saved_views"] = views
    flash(request, f"Saved view '{name}'. Saved views are kept in your browser session in this MVP.")
    return RedirectResponse(f"/explore?{query}", 303)


@router.post("/shortlist/{pid}", dependencies=[Depends(check_csrf)])
def shortlist_toggle(pid: str, request: Request, user=Depends(require_user)):
    sl = request.session.get("shortlist", [])
    sl = [x for x in sl if x != pid] if pid in sl else (sl + [pid])[-8:]
    request.session["shortlist"] = sl
    if request.headers.get("hx-request"):
        return render(request, "_shortlist_btn.html", {"pid": pid, "shortlist": sl})
    return RedirectResponse(request.headers.get("referer", "/explore"), 303)


@router.get("/compare")
def compare(request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    ids = request.query_params.get("ids", "").split(",") if request.query_params.get("ids") else request.session.get("shortlist", [])
    rows = db.all("""SELECT p.*, i.display_name AS institution,
                       (SELECT array_agg(country_iso2) FROM product_coverage pc WHERE pc.product_id = p.product_id) AS countries,
                       (SELECT count(*) FROM eligibility_rule r WHERE r.product_id = p.product_id AND r.rule_kind = 'hard') AS hard_rules,
                       (SELECT count(*) FROM document_requirement d WHERE d.product_id = p.product_id AND d.stage = 'application' AND d.mandatory) AS app_docs
                     FROM finance_product p JOIN institution i USING (institution_id) WHERE p.product_id = ANY(:ids)""", ids=ids or [""])
    return render(request, "compare.html", {"rows": rows})


@router.get("/products/{pid}")
def product_detail(pid: str, request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    p = db.one("""SELECT p.*, i.display_name AS institution, i.institution_type, i.homepage_url, i.contact_public
                  FROM finance_product p JOIN institution i USING (institution_id) WHERE p.product_id = :p""", p=pid)
    if not p:
        return render(request, "error.html", {"code": 404, "message": "Product not found or not visible to your role."}, 404)
    internal = can(user["role"], "catalogue.read_internal")
    coverage = db.all("""SELECT pc.*, c.name FROM product_coverage pc JOIN country c ON c.iso2 = pc.country_iso2 WHERE product_id = :p ORDER BY c.name""", p=pid)
    rules = db.all("""SELECT r.*, a.label AS attr_label FROM eligibility_rule r JOIN sme_attribute a ON a.code = r.attribute
                      WHERE r.product_id = :p ORDER BY r.rule_kind, r.rule_id""", p=pid)
    docs = db.all("""SELECT d.*, t.label, t.parent_code FROM document_requirement d JOIN taxonomy_term t ON t.taxonomy='document_type' AND t.code = d.document_code
                     WHERE d.product_id = :p ORDER BY CASE d.stage WHEN 'application' THEN 0 WHEN 'due_diligence' THEN 1 WHEN 'stage_triggered' THEN 2 ELSE 3 END,
                     (t.parent_code IS NULL), t.label""", p=pid)
    calls = db.all("SELECT * FROM opportunity_call WHERE product_id = :p ORDER BY closes_at DESC NULLS LAST", p=pid)
    evidence = db.all("SELECT * FROM evidence WHERE entity_type = 'product' AND entity_id = :p ORDER BY observed_at DESC", p=pid) if internal else []
    versions = db.all("SELECT publication_id, version, published_by, published_at, rationale FROM published_version WHERE entity_type='product' AND entity_id = :p ORDER BY version DESC", p=pid)
    history = db.all("SELECT * FROM review_event WHERE entity_type IN ('product','rule') AND (entity_id = :p OR entity_id = ANY(:rids)) ORDER BY created_at DESC LIMIT 30",
                     p=pid, rids=[r["rule_id"] for r in rules] or [""]) if internal else []
    lineage = db.all("SELECT file_name, sheet_name, row_ref, disposition, reason FROM import_ledger WHERE :p = ANY(target_refs) ORDER BY sheet_name, row_ref", p=pid) if internal else []
    programmes = db.all("SELECT g.programme_id, g.name, pp.relation FROM programme_product pp JOIN programme g USING (programme_id) WHERE pp.product_id = :p", p=pid)
    extra = {}
    if can(user["role"], "catalogue.edit"):
        extra["attributes"] = db.all("SELECT code, label FROM sme_attribute ORDER BY sort_order")
        extra["doc_types"] = db.all("""SELECT t.code, coalesce(p.label || ': ', '') || t.label AS label FROM taxonomy_term t
                                       LEFT JOIN taxonomy_term p ON p.taxonomy = 'document_type' AND p.code = t.parent_code
                                       WHERE t.taxonomy = 'document_type' ORDER BY coalesce(p.sort_order, t.sort_order), t.sort_order""")
    return render(request, "product.html", dict(p=p, coverage=coverage, rules=rules, docs=docs, calls=calls, evidence=evidence,
                                                 versions=versions, history=history, lineage=lineage, programmes=programmes, internal=internal,
                                                 **extra))


@router.post("/records/{etype}/{eid}/verify", dependencies=[Depends(check_csrf)])
def record_verify(etype: str, eid: str, request: Request, evidence_url: str = Form(...), excerpt: str = Form(...),
                  source_type: str = Form("official_page"), availability: str = Form(""), note: str = Form(""),
                  user=Depends(require("catalogue.verify")), db: DB = Depends(get_db)):
    wf.verify_record(db, etype, eid, evidence_url, excerpt, source_type, availability or None, note or None)
    flash(request, f"{etype.capitalize()} {eid} verified. A publisher (not you) must now publish it.")
    return RedirectResponse(_back(etype, eid, db), 303)


@router.post("/records/{etype}/{eid}/publish", dependencies=[Depends(check_csrf)])
def record_publish(etype: str, eid: str, request: Request, rationale: str = Form(...),
                   user=Depends(require("catalogue.publish")), db: DB = Depends(get_db)):
    wf.publish_record(db, etype, eid, rationale)
    flash(request, f"{etype.capitalize()} {eid} published.")
    return RedirectResponse(_back(etype, eid, db), 303)


@router.post("/records/{etype}/{eid}/state", dependencies=[Depends(check_csrf)])
def record_state(etype: str, eid: str, request: Request, state: str = Form(...), rationale: str = Form(...),
                 user=Depends(require("catalogue.publish")), db: DB = Depends(get_db)):
    wf.set_publication_state(db, etype, eid, state, rationale)
    flash(request, f"{etype.capitalize()} {eid} set to {state}. The record is kept for history.")
    return RedirectResponse(_back(etype, eid, db), 303)


@router.post("/rules/{rid}/{action}", dependencies=[Depends(check_csrf)])
def rule_action(rid: str, action: str, request: Request, rationale: str = Form(...), basis: str = Form(""),
                user=Depends(require("rules.approve")), db: DB = Depends(get_db)):
    pid = db.scalar("SELECT product_id FROM eligibility_rule WHERE rule_id = :r", r=rid)
    if action == "approve":
        wf.approve_rule(db, rid, rationale, basis or None)
        flash(request, f"Rule {rid} approved. Earlier match runs that used this product are flagged stale.")
    elif action == "reject":
        wf.reject_rule(db, rid, rationale)
        flash(request, f"Rule {rid} rejected.")
    return RedirectResponse(f"/products/{pid}#rules", 303)


def _back(etype, eid, db):
    if etype == "product":
        return f"/products/{eid}"
    if etype == "institution":
        return f"/institutions/{eid}"
    pid = db.scalar("SELECT product_id FROM opportunity_call WHERE call_id = :c", c=eid)
    return f"/products/{pid}#calls" if pid else f"/institutions/{db.scalar('SELECT institution_id FROM opportunity_call WHERE call_id = :c', c=eid)}"


SCOPE_LABEL = {"national": "National", "regional": "Regional", "pan_african": "Pan-African", "global": "Global"}


@router.get("/institutions")
def institutions(request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    """Funder directory grouped by country, with multi-country (regional / pan-African / global) funders in their own group.
    view = '' (all, grouped) | ISO2 country (that country's funders plus multi-country funders active there) | 'multi'."""
    q = request.query_params.get("q", "")
    view = request.query_params.get("view", "") or request.query_params.get("country", "")
    itype = request.query_params.get("type", "")
    rows = db.all("""SELECT i.institution_id, i.display_name, i.institution_type, i.homepage_url, i.hq_country, i.geographic_scope,
                            i.verification_status, i.publication_state, i.operating_status, i.is_demo, t.label AS type_label,
                        (SELECT count(*) FROM finance_product p WHERE p.institution_id = i.institution_id) AS products,
                        (SELECT array_agg(DISTINCT c ORDER BY c) FROM (
                            SELECT ic.country_iso2 AS c FROM institution_coverage ic WHERE ic.institution_id = i.institution_id
                            UNION SELECT pc.country_iso2 FROM finance_product p JOIN product_coverage pc USING (product_id)
                                  WHERE p.institution_id = i.institution_id) x) AS countries
                     FROM institution i LEFT JOIN taxonomy_term t ON t.taxonomy = 'institution_type' AND t.code = i.institution_type
                     WHERE i.merged_into IS NULL
                       AND (:q = '' OR i.display_name ILIKE '%' || :q || '%' OR array_to_string(i.aliases, ' ') ILIKE '%' || :q || '%')
                       AND (:t = '' OR i.institution_type = :t)
                       AND (:demo OR NOT i.is_demo)
                     ORDER BY i.display_name""", q=q, t=itype, demo=bool(request.query_params.get("include_demo")))
    names = {c["iso2"]: c["name"] for c in db.all("SELECT iso2, name FROM country")}
    national: dict[str, list] = {}
    multi = []
    for r in rows:
        r["countries"] = r["countries"] or []
        r["scope_label"] = SCOPE_LABEL.get(r["geographic_scope"], r["geographic_scope"])
        if r["geographic_scope"] != "national":
            multi.append(r)
        else:
            home = r["hq_country"] or (r["countries"][0] if len(r["countries"]) == 1 else "")
            national.setdefault(home, []).append(r)
    chips = sorted(((c, names.get(c, "Country not recorded"), len(v)) for c, v in national.items()), key=lambda x: (-x[2], x[1]))
    if view == "multi":
        groups = []
    elif view:
        groups = [(view, names.get(view, view), national.get(view, []))]
        multi = [r for r in multi if view in r["countries"]]
    else:
        groups = [(c, n, national[c]) for c, n, _ in chips]
    return render(request, "institutions.html", dict(groups=groups, multi=multi, chips=chips, total=len(rows), q=q, view=view,
                                                      itype=itype, n_multi=sum(1 for r in rows if r["geographic_scope"] != "national"),
                                                      types=taxonomy(db, "institution_type"), names=names))


@router.get("/institutions/{iid}")
def institution_detail(iid: str, request: Request, user=Depends(require("catalogue.read_published")), db: DB = Depends(get_db)):
    i = db.one("SELECT i.*, t.label AS type_label FROM institution i LEFT JOIN taxonomy_term t ON t.taxonomy='institution_type' AND t.code = i.institution_type WHERE institution_id = :i", i=iid)
    if not i:
        return render(request, "error.html", {"code": 404, "message": "Institution not found or not visible to your role."}, 404)
    internal = can(user["role"], "catalogue.read_internal")
    if not internal:
        i.pop("contact_internal", None)
    products = db.all("""SELECT p.*, (SELECT array_agg(country_iso2) FROM product_coverage pc WHERE pc.product_id = p.product_id) AS countries
                         FROM finance_product p WHERE institution_id = :i ORDER BY name""", i=iid)
    calls = db.all("SELECT * FROM opportunity_call WHERE institution_id = :i ORDER BY closes_at DESC NULLS LAST", i=iid)
    coverage = db.all("SELECT ic.*, c.name FROM institution_coverage ic JOIN country c ON c.iso2 = ic.country_iso2 WHERE institution_id = :i", i=iid)
    sources = db.all("SELECT * FROM source WHERE institution_id = :i", i=iid) if internal else []
    lineage = db.all("SELECT file_name, sheet_name, row_ref, disposition FROM import_ledger WHERE :i = ANY(target_refs) ORDER BY sheet_name, row_ref", i=iid) if internal else []
    evidence = db.all("SELECT * FROM evidence WHERE entity_type='institution' AND entity_id = :i ORDER BY observed_at DESC", i=iid) if internal else []
    return render(request, "institution.html", dict(i=i, products=products, calls=calls, coverage=coverage, sources=sources,
                                                     lineage=lineage, evidence=evidence, internal=internal))


@router.get("/programmes")
def programmes(request: Request, user=Depends(require("catalogue.read_internal")), db: DB = Depends(get_db)):
    rows = db.all("""SELECT g.*, (SELECT count(*) FROM programme_product pp WHERE pp.programme_id = g.programme_id) AS curated
                     FROM programme g ORDER BY g.active DESC, g.is_historical, g.name""")
    return render(request, "programmes.html", {"rows": rows, "tax": {t: taxonomy(db, t) for t in ("sector", "target_group", "instrument_class")},
                                                "countries": db.all("SELECT iso2, name FROM country ORDER BY name")})


@router.post("/programmes", dependencies=[Depends(check_csrf)])
async def programme_create(request: Request, user=Depends(require("programmes.manage")), db: DB = Depends(get_db)):
    form = await request.form()
    spec = {k: form.getlist(k) for k in ("countries", "sectors", "target_groups", "instrument_classes") if form.getlist(k)}
    spec["published_only"] = bool(form.get("published_only"))
    pid = db.scalar("INSERT INTO programme(name, description, filter_spec) VALUES (:n, :d, CAST(:f AS jsonb)) RETURNING programme_id",
                    n=form["name"], d=form.get("description"), f=json.dumps(spec))
    db.audit("programme.create", "programme", pid, spec)
    flash(request, "Programme view created. It is a saved filter over the master catalogue: no records were copied.")
    return RedirectResponse(f"/programmes/{pid}", 303)


@router.get("/programmes/{gid}")
def programme_view(gid: str, request: Request, user=Depends(require("catalogue.read_internal")), db: DB = Depends(get_db)):
    g = db.one("SELECT * FROM programme WHERE programme_id = :g", g=gid)
    spec = g["filter_spec"] or {}
    rows = []
    if not g["is_historical"]:
        f = {"published_only": "1" if spec.get("published_only") else None, "include_demo": "1" if spec.get("include_demo") else None}
        all_rows = explorer_query(db, {k: v for k, v in f.items() if v}, limit=1000)
        def keep(r):
            if spec.get("countries") and not set(spec["countries"]) & set(r["countries"] or []):
                return False
            if spec.get("sectors") and not set(spec["sectors"]) & set(r["sectors"] or []):
                return False
            if spec.get("target_groups") and not set(spec["target_groups"]) & set(r["target_groups"] or []):
                return False
            if spec.get("instrument_classes") and r["instrument_class"] not in spec["instrument_classes"]:
                return False
            return True
        rows = [r for r in all_rows if keep(r)]
    curated = db.all("""SELECT p.product_id, p.name, pp.relation, pp.note, i.display_name AS institution, p.verification_status, p.publication_state
                        FROM programme_product pp JOIN finance_product p USING (product_id) JOIN institution i USING (institution_id)
                        WHERE pp.programme_id = :g""", g=gid)
    return render(request, "programme.html", dict(g=g, rows=rows, curated=curated, spec=spec))


@router.get("/exports/published.{fmt}")
def export_published(fmt: str, request: Request, user=Depends(require("exports.published")), db: DB = Depends(get_db)):
    """Approved-record export. Only published, verified, non-demo records; no SME data; no internal contacts."""
    rows = db.all("SELECT * FROM v_published_product ORDER BY product_id")
    db.audit("export.published", detail={"format": fmt, "rows": len(rows)})
    if fmt == "json":
        return JSONResponse({"schema": "a2f.approved_products.v1", "generated_at": date.today().isoformat(), "count": len(rows),
                             "items": json.loads(json.dumps(rows, default=str))})
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: (";".join(v) if isinstance(v, list) else v) for k, v in r.items()})
    else:
        buf.write("no published records yet\n")
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=a2f_approved_products.csv"})
